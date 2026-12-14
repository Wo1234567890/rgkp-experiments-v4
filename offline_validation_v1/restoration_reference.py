#!/usr/bin/env python3
"""Offline patch restoration, not task validation. Python 3.9+, local Git only."""
import argparse, hashlib, json, os, re, subprocess, tempfile, time
from pathlib import Path
from collections import Counter


def require(ok, message):
    if not ok: raise ValueError(message)

def read(p): return json.loads(p.read_text())
def digest(b): return hashlib.sha256(b).hexdigest()
def sha(p): return digest(p.read_bytes())

def git(*args, allowed=(0,), extra=None):
    env={k:v for k,v in os.environ.items() if not k.startswith('GIT_')}
    env.update(GIT_TERMINAL_PROMPT='0',GIT_ALLOW_PROTOCOL='file',GIT_CONFIG_NOSYSTEM='1',GIT_CONFIG_GLOBAL=os.devnull,GIT_LFS_SKIP_SMUDGE='1',LC_ALL='C')
    if extra: env.update(extra)
    cmd=['git','-c','core.hooksPath='+os.devnull,'-c','core.fsmonitor=false','-c','core.autocrlf=false','-c','core.filemode=true','-c','core.quotePath=true','-c','core.abbrev=7','-c','color.ui=false','-c','diff.noprefix=false','-c','diff.mnemonicPrefix=false',*map(str,args)]
    r=subprocess.run(cmd,stdout=subprocess.PIPE,stderr=subprocess.PIPE,env=env,timeout=600)
    if r.returncode not in allowed: raise RuntimeError('Git '+str(args[:3])+': '+r.stderr.decode(errors='replace')[-2000:])
    return r.stdout

def collect(repo):
    tracked=git('-C',repo,'diff','--no-ext-diff','--no-textconv','HEAD','--')
    files=git('-C',repo,'ls-files','--others','--exclude-standard','-z').split(b'\0')
    report=bytearray(tracked)
    for raw in filter(None,files):
        report.extend(b'\n'+git('-C',repo,'diff','--no-index','--no-ext-diff','--no-textconv','--','/dev/null',os.fsdecode(raw),allowed=(0,1)))
    return bytes(report)

def canonical(data):
    # Abbreviated object IDs may vary across clones. Compare all other bytes,
    # including paths, mode lines, hunks and whitespace, without stripping.
    return re.sub(rb'(?m)^index [0-9a-f]+\.\.[0-9a-f]+( [0-7]+)?$',rb'index OBJECTS\1',data)

def verify(repo,commit,patch,row):
    require(git('-C',repo,'rev-parse','HEAD').decode().strip()==commit,'Restored HEAD mismatch')
    redo=collect(repo)
    row.update(replayed_patch_sha=digest(redo),patch_byte_identical=redo==patch,
               patch_content_verified=canonical(redo)==canonical(patch))
    # Reverse-check on an isolated index is not needed: same collector replay
    # checks all recorded changes including added files and mode changes.
    require(row['patch_content_verified'],'Replay diff differs from saved patch; inspect manually')
    row['restored_status']=git('-C',repo,'status','--porcelain=v1','--untracked-files=all').decode(errors='replace')


def main():
    ap=argparse.ArgumentParser(description=__doc__)
    ap.add_argument('--condition',choices=['rgkp','initial','no_skill'],default='rgkp')
    ap.add_argument('--results-dir',type=Path,help='Condition-specific batch1 directory containing task subdirectories in the same evidence schema')
    ap.add_argument('--restore',action='store_true')
    ap.add_argument('--full-copy',action='store_true',help='Avoid shared object dependency (more disk)')
    a=ap.parse_args(); root=Path.cwd().resolve()
    if a.condition!='rgkp' and a.results_dir is None: ap.error('--results-dir is required for initial/no_skill; their historical schemas are not assumed')
    base=(a.results_dir or root/'results/frozen11_with_skill_review_v1/batch1').resolve()
    require(base.is_dir(),f'Missing results directory: {base}')
    meta={t['task_id']:t for t in read(root/'metadata/batch1.json')}
    paths=sorted(p for p in base.iterdir() if p.is_dir())
    require(bool(paths),'No task directories')
    if a.condition=='rgkp' and a.results_dir is None: require(len(paths)==47,'Expected 47 task directories')
    dest=root/'offline_validation/restored_v2'/a.condition
    if a.restore: dest.mkdir(parents=True,exist_ok=True)
    rows=[]
    for p in paths:
        row=dict(task=p.name,condition=a.condition,source=str(p),execution_complete=(p/'complete.json').is_file(),execution_error=(p/'error.json').is_file(),validation_verdict='NOT_EVALUATED',patch_content_verified=False,ignored_files_verified=False,artifact_completeness='UNKNOWN'); rows.append(row)
        try:
            t=meta[p.name]; e=read(p/'evidence.json'); before=read(p/'initial_repository.json'); spec=read(p/'spec.json'); patch_path=p/'changes.diff'; patch=patch_path.read_bytes(); commit=t['repo_commit']
            require(re.fullmatch('[0-9a-f]{40}',commit) and before['exit_code']==0 and before['stdout'].splitlines()==[commit],'Base commit evidence mismatch')
            require(spec['task']==p.name and sha(p/'task.md')==spec['task_sha'],'Task identity/hash mismatch')
            if t.get('task_file'): require(sha(root/t['task_file'])==spec['task_sha'],'Metadata task hash mismatch')
            require(t['repo_source']=='git','Non-git source needs separate adaptation')
            owner,name=t['repo_url'].rstrip('/').split('/')[-2:]; repo=root/'repositories'/f'{owner}__{name.removesuffix(".git")}__{commit}'
            require(repo.is_dir() and git('-C',repo,'rev-parse','HEAD').decode().strip()==commit,'Local source missing or wrong commit')
            require(not git('-C',repo,'status','--porcelain'),'Local source dirty')
            row.update(commit=commit,source_repo=str(repo),patch_sha=digest(patch),patch_bytes=len(patch),no_diff=not patch.strip(),ignored_files_not_collected=e.get('ignored_files_not_collected'),artifact_completeness='UNKNOWN_IGNORED_FILES' if e.get('ignored_files_not_collected') else 'UNKNOWN_OTHER_ARTIFACTS',source_patch_hash_verified=False,shared_objects=not a.full_copy)
            if row['execution_complete']:
                require(read(p/'complete.json')['evidence_sha']==row['patch_sha'],'Patch hash mismatch')
                row['source_patch_hash_verified']=True
            require(not (e.get('truncated') or e.get('binary_diff_present') or e.get('omitted_untracked')),'Incomplete patch evidence')
            target=dest/p.name
            if not a.restore:
                row['status']='NO_DIFF' if row['no_diff'] else 'READY'; continue
            if target.exists():
                row['workspace']=str(target); row['status']='EXISTING_RECHECK_FAILED'
                verify(target,commit,patch,row)
                row['status']='RESTORED_NO_DIFF' if row['no_diff'] else 'RESTORED_PATCH_VERIFIED'; continue
            temp=Path(tempfile.mkdtemp(prefix=p.name+'-attempt-',dir=dest)); row['attempt_path']=str(temp)
            git('clone','--no-local' if a.full_copy else '--shared','--no-checkout','--',repo,temp)
            git('-C',temp,'checkout','--detach',commit)
            require(not git('-C',temp,'status','--porcelain'),'Clone not clean')
            if not row['no_diff']:
                git('-C',temp,'apply','--check','--whitespace=nowarn',patch_path)
                git('-C',temp,'apply','--whitespace=nowarn',patch_path)
            verify(temp,commit,patch,row)
            # Detect concurrent attempts without replacing an existing workspace.
            require(not target.exists(),'Destination appeared during restoration')
            temp.rename(target); row['workspace']=str(target); row.pop('attempt_path',None)
            row['status']='RESTORED_NO_DIFF' if row['no_diff'] else 'RESTORED_PATCH_VERIFIED'
        except Exception as ex:
            row.update(
                status='EXISTING_RECHECK_FAILED'
                if row.get('status') == 'EXISTING_RECHECK_FAILED'
                else 'BLOCKED',
                reason=str(ex),
            )
        finally: print(p.name,row.get('status'),row.get('reason',''),flush=True)
    print('\nSUMMARY:',dict(Counter(r['status'] for r in rows)))
    print('Execution incomplete:',sum(not r['execution_complete'] for r in rows))
    print('Ignored artifact completeness unresolved:',sum(r['artifact_completeness']=='UNKNOWN_IGNORED_FILES' for r in rows))
    if a.restore:
        report=dest/f'restoration_report_{time.time_ns()}.json'; report.write_text(json.dumps(rows,indent=2)+'\n'); print('Report:',report)
    print('No agent, verifier, or LLM API invoked. No task verdicts assigned.')
if __name__=='__main__': main()
