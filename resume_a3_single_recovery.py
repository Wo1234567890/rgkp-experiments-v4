#!/usr/bin/env python3
"""Resume original A1/A2/A3 runners without changing their provenance or old artifacts."""
import argparse, importlib, fcntl, time, uuid
from pathlib import Path
from collections import Counter


def credit_error(d, m):
    for name in ('result.json', 'agent_error.json', 'stderr.log'):
        p = d / name
        if p.is_file():
            s = p.read_text(errors='replace').lower()
            if 'credit balance is too low' in s or 'insufficient credits' in s:
                return True
    return False


def network_error(d):
    import json
    for name, field in [('result.json', 'result'), ('agent_error.json', 'message')]:
        p = d / name
        if not p.is_file():
            continue
        obj = json.loads(p.read_text())
        msg = str(obj.get(field, '')).lower()
        if any(x in msg for x in (
            'unknown_certificate_verification_error',
            'unable to connect to api',
            'unexpected_eof_while_reading',
            'ssl_error_syscall',
            'certificate verify failed',
            'econnreset',
            'api connection error'
        )):
            return True
    return False


def run(variant, execute):
    m = importlib.import_module(f'run_{variant}_batch1_3runs_no_verifier')
    entries, agent, run_agent, u = m.preflight()
    m.OUT.mkdir(parents=True, exist_ok=True)
    with (m.OUT / '.cohort.lock').open('a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        jobs = []
        counts = Counter()
        for e in entries:
            tid = e[0]['task_id']
            for r in range(1, 4):
                d = m.OUT / tid / f'run_{r:02d}'
                cfg = {**e[3], 'replicate': r, 'execution_id': f'{variant}-batch1-{tid}-{r:02d}'}
                if variant != 'a3' or tid != 'similarity-search-patterns' or r != 2:
                    continue

                if not d.exists():
                    kind = 'new'
                else:
                    state = m.verify_saved(d, cfg)
                    if state == 'saved_completed':
                        kind = 'keep_completed'
                    elif state == 'saved_agent_failure' and credit_error(d, m):
                        kind = 'retry_credit'
                    elif state == 'saved_agent_failure' and network_error(d):
                        kind = 'retry_network'
                    elif (
                        state != 'saved_completed'
                        and (d / 'execution_error.json').is_file()
                        and 'CalledProcessError' in (d / 'execution_error.json').read_text()
                        and 'docker' in (d / 'execution_error.json').read_text()
                        and 'api_retry' in (d / 'trajectory.jsonl').read_text()
                    ):
                        kind = 'retry_network'
                    else:
                        kind = 'preserve_review'
                        print('REVIEW (not retried):', d, flush=True)
                counts[kind] += 1
                if kind in ('new', 'retry_credit', 'retry_network'):
                    jobs.append((e, r, d, kind))
        print(variant, 'PLAN:', dict(counts), flush=True)
        if not execute:
            return
        for i, (e, r, d, kind) in enumerate(jobs, 1):
            print(f'{variant} [{i}/{len(jobs)}] {e[0]["task_id"]} run_{r:02d} {kind}', flush=True)
            if kind in ('retry_credit', 'retry_network'):
                archive = m.OUT.parent / 'retry_archive' / d.parent.name / d.name / (time.strftime('%Y%m%dT%H%M%S') + '-' + uuid.uuid4().hex[:8])
                archive.parent.mkdir(parents=True, exist_ok=True)
                d.rename(archive)
                print('ARCHIVED:', archive, flush=True)
            status = m.execute(e, r, agent, run_agent, u)
            counts[status] += 1
            m.save(m.OUT / 'resume_progress.json', dict(counts))
            print(status, flush=True)
            if status != 'saved_completed':
                if credit_error(d, m):
                    raise SystemExit('CREDIT ERROR: stopped all subsequent runs; saved artifacts preserved')
                if network_error(d):
                    raise SystemExit('NETWORK ERROR: stopped; saved artifacts preserved')
                if status == 'saved_agent_failure':
                    cfg = {
                        **e[3],
                        'replicate': r,
                        'execution_id': f'{variant}-batch1-{e[0]["task_id"]}-{r:02d}'
                    }
                    verified = m.verify_saved(d, cfg)
                    if verified != 'saved_agent_failure':
                        raise RuntimeError(f'Unexpected saved state: {verified}')
                    print('SKIP FAILED RUN: saved artifacts verified; continuing:', d, flush=True)
                    continue
                raise SystemExit('UNEXPECTED RUN STATE: stopped for review; saved artifacts preserved')
        print(variant, 'RESUME SUMMARY:', dict(counts), flush=True)


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--variants', nargs='+', choices=['a1','a2','a3'], default=['a3','a2'])
    p.add_argument('--execute', action='store_true')
    args = p.parse_args()
    for variant in args.variants:
        run(variant, args.execute)

if __name__ == '__main__':
    main()
