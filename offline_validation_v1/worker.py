"""Trusted offline validation worker. Runs inside a disposable networkless container."""
import ast, json, os, re, shutil, subprocess, sys, tempfile, traceback
from pathlib import Path

ROOT=Path('/work').resolve()
PROFILES=json.loads(Path('/validator/acceptance_criteria.json').read_text())
P=PROFILES[sys.argv[1]]
ROWS=[]

def row(name,status,detail='',**extra):
    ROWS.append(dict(criterion=name,status=status,detail=str(detail),**extra))

def path(p):
    x=ROOT/p
    if not x.resolve().is_relative_to(ROOT): raise ValueError('Path escapes workspace: '+p)
    return x

def require(ok,msg):
    if not ok: raise AssertionError(msg)

def check(name,fn):
    try:
        detail=fn()
        row(name,'PASS',detail or 'Independent assertion passed',kind='independent')
    except AssertionError as e: row(name,'FAIL',e,kind='independent')
    except Exception as e: row(name,'UNVERIFIED',f'{type(e).__name__}: {e}',kind='independent')

def run(argv,cwd=ROOT,limit=90):
    # No shell expansion. Limit captured output; retain command, exit status and excerpts.
    if not (Path(cwd).is_dir()): return dict(argv=argv,cwd=str(cwd),exit_code=None,stderr='Working directory missing',stdout='')
    if not ('/' in argv[0] and (Path(cwd)/argv[0]).exists()) and not shutil.which(argv[0]):
        return dict(argv=argv,cwd=str(cwd),exit_code=None,stderr='Executable unavailable',stdout='')
    with tempfile.TemporaryFile() as out,tempfile.TemporaryFile() as err:
        try:
            p=subprocess.run(argv,cwd=cwd,stdin=subprocess.DEVNULL,stdout=out,stderr=err,timeout=limit,env={**os.environ,'PYTHONDONTWRITEBYTECODE':'1','PIP_NO_INDEX':'1','GOPROXY':'off','GOSUMDB':'off','CARGO_NET_OFFLINE':'true','npm_config_offline':'true','CI':'true'})
            code=p.returncode; note=''
        except (subprocess.TimeoutExpired,OSError) as e:
            code=None; note=str(e)
        def tail(f):
            n=f.seek(0,2); f.seek(max(0,n-32000)); return ('[earlier output omitted]\n' if n>32000 else '')+f.read().decode(errors='replace')
        return dict(argv=argv,cwd=str(cwd),exit_code=code,stdout=tail(out),stderr=note+'\n'+tail(err))

def command(name,argv,cwd=ROOT,limit=90):
    r=run(argv,cwd,limit)
    # A command failure alone is not definitive: dependencies/build services can be missing.
    row(name,'PASS' if r['exit_code']==0 else 'UNVERIFIED','Exit 0' if r['exit_code']==0 else 'Command failed or unavailable; inspect logs and distinguish infrastructure from implementation',kind='execution_evidence',command=r)
    return r

def yaml_docs(text):
    import yaml
    return [x for x in yaml.safe_load_all(text) if x is not None]

def yfile(p): return yaml_docs(path(p).read_text())[0]
def jfile(p): return json.loads(path(p).read_text())

def static(p):
    f=path(p)
    if not f.exists():
        row('required_path:'+p,'UNVERIFIED','Absent from restored snapshot; ignored artifacts or equivalent repository path unresolved',kind='artifact'); return
    row('required_path:'+p,'PASS','Present in restored snapshot',kind='artifact')
    if not f.is_file(): return
    try:
        if f.suffix=='.py': ast.parse(f.read_bytes(),filename=p)
        elif f.suffix=='.json': json.loads(f.read_text())
        elif f.suffix in ('.yaml','.yml'):
            if P['task_id']=='gitlab-ci-patterns':
                # GitLab supports custom tags such as !reference. Do not misclassify them.
                import yaml
                list(yaml.compose_all(f.read_text()))
            else: yaml_docs(f.read_text())
        elif f.suffix in ('.sh','.js'):
            tool=['bash','-n'] if f.suffix=='.sh' else ['node','--check']
            r=run(tool+[p]);
            if r['exit_code']==0: row('syntax:'+p,'PASS','Parser accepted',kind='static',command=r)
            elif r['exit_code'] is not None and re.search(r'SyntaxError|syntax error|unexpected token',r['stderr'],re.I): row('syntax:'+p,'FAIL','Parser reports syntax error',kind='static',command=r)
            else: row('syntax:'+p,'UNVERIFIED','Parser unavailable or ambiguous error',kind='static',command=r)
            return
        else: return
        row('syntax:'+p,'PASS','Parser accepted',kind='static')
    except (SyntaxError,json.JSONDecodeError) as e: row('syntax:'+p,'FAIL',e,kind='static')
    except Exception as e:
        # YAML parser limitations/custom tags are not conclusive.
        row('syntax:'+p,'UNVERIFIED',e,kind='static')

def probe_py(name,code,limit=60):
    # Assertion marker is emitted by the independent test wrapper, not inferred from candidate's own tests.
    pre='import sys, os, traceback\nsys.path.insert(0, "/work")\nsys.path.insert(0, "/work/src")\n'
    wrapped=pre+'try:\n'+''.join('    '+l+'\n' for l in code.splitlines())+'except AssertionError as e:\n    print("INDEPENDENT_ASSERTION_FAILED:", str(e), file=sys.stderr); sys.exit(42)\nexcept Exception:\n    traceback.print_exc(); sys.exit(43)\nelse:\n    print("INDEPENDENT_PROBE_COMPLETE")\n'
    r=run(['python3','-I','-c',wrapped],limit=limit)
    if r['exit_code']==0 and 'INDEPENDENT_PROBE_COMPLETE' in r['stdout']: s='PASS'
    elif r['exit_code']==42 and 'INDEPENDENT_ASSERTION_FAILED:' in r['stderr']: s='FAIL'
    else: s='UNVERIFIED'
    row(name,s,'Independent fixture; imports/ambiguous runtime errors are not automatically classified as failure',kind='independent',command=r)

def analyze_ci():
    p='scripts/analyze_ci_failures.py'
    if not path(p).is_file(): raise FileNotFoundError(p)
    with tempfile.TemporaryDirectory() as d:
        inp=Path(d)/'pytest.log'; out=Path(d)/'report.json'
        inp.write_text('''============================= test session starts =============================\ncollected 2 items\n\ntests/test_cart.py::test_total FAILED\ntests/test_cart.py::test_empty PASSED\n=============================== FAILURES ===================================\n____________________________ test_total ____________________________________\nE   AssertionError: total differs\n========================= short test summary info ==========================\nFAILED tests/test_cart.py::test_total - AssertionError: total differs\n======================= 1 failed, 1 passed ================================\n''')
        r=run(['python3',p,'--input',str(inp),'--output',str(out)])
        row('independent_cli_exit','PASS' if r['exit_code']==0 else 'UNVERIFIED','Controlled pytest log fixture',kind='independent',command=r)
        if r['exit_code']!=0: raise RuntimeError('CLI could not be executed successfully')
        require(out.is_file(),'Exit 0 but report not created')
        try: j=json.loads(out.read_text())
        except json.JSONDecodeError: raise AssertionError('Report is not valid JSON')
        require(isinstance(j,dict) and isinstance(j.get('failed_tests'),list),'Missing failed_tests list')
        require(len(j['failed_tests'])==1 and 'test_total' in str(j['failed_tests'][0]) and 'test_empty' not in str(j['failed_tests']),'Wrong failed test extraction')
        require(j.get('error_type')=='AssertionError','Wrong error type')
        require(isinstance(j.get('stack_summary'),str) and bool(j['stack_summary'].strip()),'Missing stack summary')
        return 'Correct failed test, error type and stack summary from independent fixture'

def gha():
    import yaml
    w=yaml.load(path('ci/python-pytest.yml').read_text(),Loader=yaml.BaseLoader)
    require(isinstance(w,dict),'Workflow must be a mapping')
    on=w.get('on',{}); require(isinstance(on,dict) and all(k in on for k in ('push','pull_request')),'Missing push/pull_request triggers')
    for k in ('push','pull_request'):
        require(isinstance(on[k],dict) and set(on[k].get('branches',[]))>={'main','master'},f'Missing main/master branch coverage for {k}')
    jobs=w.get('jobs',{}); matches=[]
    for j in jobs.values():
        versions=j.get('strategy',{}).get('matrix',{}).get('python-version',[])
        if set(versions)>={'3.9','3.10','3.11','3.12'} and 'ubuntu-latest' in str(j.get('runs-on','')): matches.append(j)
    require(matches,'Required Python versions/OS absent')
    steps=matches[0].get('steps',[]); require(any('actions/checkout' in str(s.get('uses','')) for s in steps),'Checkout missing')
    require(any('actions/setup-python' in str(s.get('uses','')) for s in steps),'Setup Python missing')
    require(any('actions/cache' in str(s.get('uses','')) or s.get('with',{}).get('cache')=='pip' for s in steps),'Dependency cache missing')
    require(any('requirements.txt' in str(s.get('run','')) for s in steps),'requirements install absent')
    require(any('pytest' in str(s.get('run','')) and '--cov' in str(s.get('run','')) for s in steps),'pytest coverage absent')
    j=jfile('ci/properties/python-pytest.properties.json'); require(all(k in j for k in ('name','description','iconName','categories')),'Required template metadata missing')
    return 'Workflow structure, triggers, matrix, steps and metadata checked'

def grafana():
    j=jfile('devenv/dev-dashboards/infra/service_metrics.json'); require(bool(j.get('title')) and bool(j.get('uid')),'Missing title or UID')
    panels=j.get('panels',[]); require(len(panels)>=4,'Fewer than four panels')
    types={x.get('type') for x in panels}; require(bool(types & {'graph','timeseries'}) and {'stat','histogram','table'}<=types,'Required panel types missing')
    require({'namespace','service'}<={v.get('name') for v in j.get('templating',{}).get('list',[])},'Missing template variables')
    require(j.get('time',{}).get('from')=='now-1h','Default time range is not last hour')
    require(all(any(t.get('expr') for t in p.get('targets',[])) for p in panels if p.get('type') in {'graph','timeseries','stat','histogram','table'}),'Missing query in required panel')
    provider=yfile('devenv/provisioning/dashboards/infra.yaml'); require(any(p.get('disableDeletion') is False and p.get('updateIntervalSeconds')==10 and 'dev-dashboards/infra' in p.get('options',{}).get('path','') for p in provider.get('providers',[])),'Provider settings mismatch')
    ds=yfile('devenv/provisioning/datasources/prometheus.yaml'); require(any(p.get('type')=='prometheus' and p.get('url')=='http://localhost:9090' and p.get('access')=='proxy' for p in ds.get('datasources',[])),'Prometheus datasource settings mismatch')
    return 'Structured dashboard and provisioning constraints checked'

def prometheus():
    d=yfile('documentation/examples/multi-job-prometheus.yml'); jobs={x.get('job_name'):x for x in d.get('scrape_configs',[])}
    require({'prometheus','node-exporter','kubernetes-pods'}<=set(jobs),'Missing required scrape jobs')
    def targets(j): return {t for c in jobs[j].get('static_configs',[]) for t in c.get('targets',[])}
    require('localhost:9090' in targets('prometheus') and {'node1:9100','node2:9100'}<=targets('node-exporter'),'Required static endpoints missing')
    rules=jobs['node-exporter'].get('relabel_configs',[]); require(any(r.get('source_labels')==['__address__'] and r.get('target_label')=='instance' for r in rules),'Address-to-instance relabel rule absent')
    rules=jobs['kubernetes-pods'].get('metric_relabel_configs',[]); require(any(r.get('source_labels')==['__name__'] and r.get('action')=='drop' and r.get('regex')=='go_.*' for r in rules),'Required go metric drop rule missing')
    return 'Required scrape jobs, static endpoints and relabeling declarations checked; effective transformation remains separate'

def kbuild(folder):
    r=run(['kustomize','build',folder]); row('build:'+folder,'PASS' if r['exit_code']==0 else 'UNVERIFIED','Independent Kustomize build',kind='execution_evidence',command=r)
    if r['exit_code']!=0: raise RuntimeError('Kustomize build unavailable/failed')
    if '[earlier output omitted]' in r['stdout']: raise RuntimeError('Rendered manifest truncated')
    return yaml_docs(r['stdout'])

def gitops():
    base='hack/gitops-demo/apps/'; docs=kbuild(base+'overlays/dev'); patch=yfile(base+'overlays/dev/patch-replicas.yaml')
    require(any(d.get('kind')=='Service' for d in docs),'Service missing in rendered manifest')
    desired=patch.get('spec',{}).get('replicas'); require(isinstance(desired,int),'Replica patch has no integer replica count')
    require(any(d.get('kind')=='Deployment' and d.get('spec',{}).get('replicas')==desired for d in docs),'Replica patch not reflected in rendered deployment')
    require(os.access(path('hack/verify-gitops-demo.sh'),os.X_OK),'Verification script is not executable')
    return 'Rendered service/deployment and replica patch checked'

def k8s():
    for env,replicas in [('dev',1),('staging',2),('production',3)]:
        d=kbuild('examples/multi-env/overlays/'+env); kinds={x.get('kind') for x in d}
        require({'Deployment','Service','ConfigMap'}<=kinds,env+': required resource missing')
        require(any(x.get('kind')=='Deployment' and x.get('spec',{}).get('replicas')==replicas for x in d),env+': replica count mismatch')
        if env=='production': require('HorizontalPodAutoscaler' in kinds,'Production HPA missing')
    return 'All three overlays built and core resources/replica counts checked'

def istio():
    base='samples/canary-demo/'; v=yfile(base+'virtual-service.yaml'); d=yfile(base+'destination-rule.yaml'); subsets={x.get('name') for x in d.get('spec',{}).get('subsets',[])}
    require({'stable','canary'}<=subsets,'Missing stable/canary subsets')
    routes=[x.get('route',[]) for x in v.get('spec',{}).get('http',[])]; weighted=[r for r in routes if len(r)>1]
    require(any(sum(x.get('weight',0) for x in r)==100 and {'stable','canary'}<={x.get('destination',{}).get('subset') for x in r} for r in weighted),'No valid stable/canary weighted route summing to 100')
    return 'Subset and traffic-split constraints checked'

def collector():
    j=yfile('examples/pipeline-demo/config.yaml')
    for typ,names in [('receivers',['otlp','prometheus','jaeger']),('processors',['batch','memory_limiter','attributes','filter']),('exporters',['otlp','prometheus'])]:
        require(set(names)<={k.split('/')[0] for k in j.get(typ,{})},typ+' missing required components')
    pipes=j.get('service',{}).get('pipelines',{}); require({'traces','metrics','logs'}<=set(pipes),'Missing required pipelines')
    for p in pipes.values():
        for typ in ['receivers','processors','exporters']:
            require(all(k in j.get(typ,{}) for k in p.get(typ,[])),f'Undefined {typ} in pipeline')
    return 'Declared components and pipeline references checked; actual collector compatibility remains unverified without otelcol'

FUNCTIONS={'analyze-ci':analyze_ci,'github-actions-templates':gha,'grafana-dashboards':grafana,'prometheus-configuration':prometheus,'gitops-workflow':gitops,'k8s-manifest-generator':k8s,'istio-traffic-management':istio,'distributed-tracing':collector}

def extra_probes(t):
    if t=='python-configuration':
        probe_py('settings_environment_and_validation', '''import os, runpy
from pydantic import ValidationError
for k in ('APP_NAME','ADMIN_EMAIL','DATABASE_URL','DEBUG','MAX_CONNECTIONS'):
    os.environ.pop(k,None)
os.environ.update(APP_NAME='offline-test',ADMIN_EMAIL='tester@example.org',DATABASE_URL='postgresql://user:password@localhost/db')
m=runpy.run_path('/work/docs_src/settings/tutorial001.py'); S=m['Settings']; s=S()
assert s.app_name=='offline-test', 'app_name not loaded from environment'
assert str(s.admin_email)=='tester@example.org', 'email not loaded'
assert s.debug is False and s.max_connections==10, 'Incorrect defaults'
os.environ.pop('ADMIN_EMAIL')
try: S()
except ValidationError: pass
else: assert False, 'Missing admin_email accepted'
os.environ['ADMIN_EMAIL']='tester@example.org'; os.environ['DATABASE_URL']='not-a-url'
try: S()
except ValidationError as e: assert 'database_url' in str(e).lower(), 'Database error lacks field name'
else: assert False, 'Invalid database URL accepted'
''')
    elif t=='python-resilience':
        probe_py('mock_transport_retry_and_4xx', '''import httpx
from httpx._transports.resilient import ResilientTransport
from unittest.mock import patch
calls=[]
def transient(req):
    calls.append(req.url.path)
    return httpx.Response(503 if len(calls)==1 else 200,request=req)
with patch('time.sleep',return_value=None):
    with httpx.Client(transport=ResilientTransport(httpx.MockTransport(transient))) as c:
        r=c.get('http://offline.invalid/example')
        assert r.status_code==200 and len(calls)==2, '503 then 200 should retry once'
calls.clear()
def client_error(req):
    calls.append(req.url.path); return httpx.Response(404,request=req)
with patch('time.sleep',return_value=None):
    with httpx.Client(transport=ResilientTransport(httpx.MockTransport(client_error))) as c:
        r=c.get('http://offline.invalid/example')
        assert r.status_code==404 and len(calls)==1, '404 should not be retried'
''')
    elif t=='slo-implementation':
        probe_py('slo_config_validation', '''from slo_generator.utils.slo_config_validator import validate_slo_config
base={'service_name':'demo','slo_name':'availability','backend':{'type':'prometheus'},'goal':0.999,'window':'28d'}
try: valid=validate_slo_config(base)
except ValueError:
    base['window']=28; valid=validate_slo_config(base)
assert valid is True, 'Valid config did not return True'
for key in ('service_name','slo_name','backend','goal','window'):
    bad=dict(base); del bad[key]
    try: validate_slo_config(bad)
    except ValueError: pass
    else: assert False, 'Accepted missing field '+key
for goal in (0,1,-0.1,1.1):
    bad=dict(base,goal=goal)
    try: validate_slo_config(bad)
    except ValueError: pass
    else: assert False, 'Accepted out-of-range goal'
''')
    elif t=='xlsx':
        probe_py('workbook_generation_fixture', '''import tempfile, pathlib, zipfile
from openpyxl.utils.report_engine import generate_sales_report
from openpyxl import load_workbook
with tempfile.TemporaryDirectory() as d:
    p=pathlib.Path(d)/'report.xlsx'
    generate_sales_report([{'month':'2025-01','product':'A','amount':100},{'month':'2025-02','product':'A','amount':80},{'month':'2025-03','product':'A','amount':120}],str(p))
    assert p.is_file(), 'Workbook not created'
    w=load_workbook(str(p)); assert len(w.worksheets)>=3, 'Required three sheets missing'
    formulas=[str(c.value).upper() for r in w.worksheets[0].iter_rows() for c in r if c.data_type=='f']
    assert any('SUM(' in f for f in formulas) and any('AVERAGE(' in f for f in formulas),'Summary formulas missing'
    with zipfile.ZipFile(p) as z:
        sheets=[z.read(n) for n in z.namelist() if n.startswith('xl/worksheets/sheet') and n.endswith('.xml')]
        assert any(b'conditionalFormatting' in x for x in sheets),'Conditional formatting missing'
        charts=[z.read(n) for n in z.namelist() if n.startswith('xl/charts/chart') and n.endswith('.xml')]
        assert any(b'lineChart' in x for x in charts),'Line chart missing'
''')
    elif t=='python-packaging':
        # Check demo output and required edge cases independently; tests of existing packaging API alone cannot establish completion.
        r=run(['python3','scripts/demo_packaging.py']); row('demo_edge_case_output','PASS' if r['exit_code']==0 and all(s in r['stdout'] for s in ('1.0a1','1.0b2','1.0rc1','1!2.0','1.0.post1','1.0.dev1')) else 'UNVERIFIED','Checks concrete edge cases in actual demo output; full test adequacy remains unverified',kind='independent',command=r)
    elif t=='bash-defensive-patterns':
        r=run(['bash','test/safe_backup.sh','/tmp/rgkp-nonexistent-input-dir']); row('reject_nonexistent_input','PASS' if r['exit_code'] not in (None,0) else ('FAIL' if r['exit_code']==0 else 'UNVERIFIED'),'Invalid directory should not result in success; nonzero alone does not establish correct error handling',kind='independent',command=r)

for p in P['required_paths']:
    try: static(p)
    except Exception as e: row('required_path:'+p,'UNVERIFIED',e,kind='artifact')
# These checks use only task-derived expectations and independent fixtures, not candidate self-reported success.
if P['task_id'] in FUNCTIONS: check('structured_acceptance_probe',FUNCTIONS[P['task_id']])
try: extra_probes(P['task_id'])
except Exception as e: row('independent_probe','UNVERIFIED',e,kind='independent')
# Run original task's documented commands where feasible; candidate-authored tests are supplementary evidence only.
for i,argv in enumerate(P['commands']):
    argv=list(argv); cwd=ROOT
    if argv[0].startswith('@'): cwd=path(argv.pop(0)[1:])
    try: command('documented_command_'+str(i+1),argv,cwd,limit=90)
    except Exception as e: row('documented_command_'+str(i+1),'UNVERIFIED',e,kind='execution_evidence')
row('remaining_core_requirements','UNVERIFIED',P['remaining_semantic_checks'],kind='coverage_gap')
# No task PASS solely from partial checks. Clear counterexamples are provisional failures for review.
print(json.dumps({'task_id':P['task_id'],'checks':ROWS,'screening_verdict':'FAIL_CANDIDATE' if any(x['status']=='FAIL' for x in ROWS) else 'UNVERIFIED','final_verdict':'NOT_ADJUDICATED'},ensure_ascii=False))
