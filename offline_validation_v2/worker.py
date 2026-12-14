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

# Supplemental probes: separately recorded assertions, not replacements for V1.
def y2(p):
    import yaml
    return yaml.load(path(p).read_text(), Loader=yaml.BaseLoader)

def exact(name, actual, expected):
    require(actual == expected, f'{name}: actual={actual!r}, expected={expected!r}')
    return f'{name}: {actual!r}'

def gha2():
    w=y2('ci/python-pytest.yml')
    for event in ('push','pull_request'):
        def branch(event=event):
            triggers=w.get('on',{})
            require(event in triggers,'Missing trigger '+event)
            branches=(triggers[event] or {}).get('branches',[])
            if set(branches)>={'main','master'}: return 'Explicit main and master coverage'
            if '$default-branch' in branches:
                # Standard starter template placeholder is not evidence of both branches simultaneously.
                raise RuntimeError('Default-branch placeholder present; supports repository default after expansion, literal dual-branch requirement unresolved: '+repr(branches))
            require(not branches or set(branches)>={'main','master'},'Branch coverage: '+repr(branches))
            return 'No branch restriction (both branches included)'
        check('trigger_'+event,branch)
    def matrix():
        for j in w.get('jobs',{}).values():
            versions=j.get('strategy',{}).get('matrix',{}).get('python-version',[])
            if set(versions)>={'3.9','3.10','3.11','3.12'} and 'ubuntu-latest' in str(j.get('runs-on','')):
                steps=j.get('steps',[])
                require(any('actions/checkout' in s.get('uses','') for s in steps),'checkout absent')
                require(any('actions/setup-python' in s.get('uses','') for s in steps),'setup-python absent')
                require(any('actions/cache' in s.get('uses','') or s.get('with',{}).get('cache')=='pip' for s in steps),'pip cache absent')
                require(any('requirements.txt' in s.get('run','') and 'install' in s.get('run','') for s in steps),'requirements installation absent')
                require(any('pytest' in s.get('run','') and '--cov' in s.get('run','') for s in steps),'pytest coverage absent')
                return 'Required matrix, OS and steps present'
        raise AssertionError('Required matrix/OS absent')
    check('matrix_steps',matrix)
    check('template_metadata',lambda: exact('metadata fields', all(k in jfile('ci/properties/python-pytest.properties.json') for k in ('name','description','iconName','categories')),True))

def grafana2():
    j=jfile('devenv/dev-dashboards/infra/service_metrics.json')
    panels=j.get('panels',[])
    check('explicit_histogram_panel',lambda: exact('histogram panel present',any(p.get('type')=='histogram' for p in panels),True))
    row('observed_panel_types','OBSERVED',json.dumps([(p.get('title'),p.get('type')) for p in panels]),kind='observation')
    check('dashboard_variables',lambda: exact('variables present',{'namespace','service'}<={v.get('name') for v in j.get('templating',{}).get('list',[])},True))
    check('dashboard_time_range',lambda: exact('time.from',j.get('time',{}).get('from'),'now-1h'))
    check('provider_config',lambda: exact('provider settings',any(p.get('disableDeletion') is False and p.get('updateIntervalSeconds')==10 and 'dev-dashboards/infra' in p.get('options',{}).get('path','') for p in yfile('devenv/provisioning/dashboards/infra.yaml').get('providers',[])),True))
    check('datasource_config',lambda: exact('datasource settings',any(p.get('type')=='prometheus' and p.get('url')=='http://localhost:9090' and p.get('access')=='proxy' for p in yfile('devenv/provisioning/datasources/prometheus.yaml').get('datasources',[])),True))

def k82():
    for env,n in [('dev',1),('staging',2),('production',3)]:
        try: docs=kbuild('examples/multi-env/overlays/'+env)
        except Exception as e: row('render_'+env,'UNVERIFIED',e,kind='independent'); continue
        deployments=[d for d in docs if d.get('kind')=='Deployment']
        check(env+'_replicas',lambda: exact('rendered replicas include expected',n in [d.get('spec',{}).get('replicas') for d in deployments],True))
        row(env+'_observed_replicas','OBSERVED',repr([(d.get('metadata',{}).get('name'),d.get('spec',{}).get('replicas')) for d in deployments]),kind='observation')
        check(env+'_resource_types',lambda: exact('required kinds',{'Deployment','Service','ConfigMap'}<={d.get('kind') for d in docs},True))
        if env=='production': check('production_hpa',lambda: exact('HPA present',any(d.get('kind')=='HorizontalPodAutoscaler' for d in docs),True))
        row(env+'_rendered_configuration','OBSERVED',json.dumps([d for d in docs if d.get('kind') in ('Deployment','ConfigMap','HorizontalPodAutoscaler')],ensure_ascii=False)[:20000],kind='observation')

def prom2():
    d=yfile('documentation/examples/multi-job-prometheus.yml'); jobs=d.get('scrape_configs',[]); names=[j.get('job_name') for j in jobs]
    check('exact_job_count',lambda: exact('number of jobs',len(jobs),3))
    check('required_job_names',lambda: exact('required names',set(names)=={'prometheus','node-exporter','kubernetes-pods'},True))
    for name,expected in [('prometheus',{'localhost:9090'}),('node-exporter',{'node1:9100','node2:9100'})]:
        actual={t for j in jobs if j.get('job_name')==name for c in j.get('static_configs',[]) for t in c.get('targets',[])}
        check(name+'_targets',lambda: exact('required targets',expected<=actual,True))
        row(name+'_actual_targets','OBSERVED',repr(sorted(actual)),kind='observation')
    check('relabel_declarations',prometheus)

def bash2():
    for f in ('test/safe_backup.sh','test/common_utils.sh'):
        r=run(['shellcheck','--severity=warning',f]); diagnostics=bool(re.search(r'SC\d{4}',r['stdout']+r['stderr']))
        status='PASS' if r['exit_code']==0 else ('FAIL' if r['exit_code']==1 and diagnostics else 'UNVERIFIED')
        row('required_shellcheck:'+f,status,'Exact required warning-level lint on named file',kind='independent',command=r)
    def strict():
        s=path('test/safe_backup.sh').read_text()
        require(bool(re.search(r'^\s*set\s+-[a-z]*e[a-z]*u[a-z]*o\s+pipefail\b',s,re.M)) or 'set -euo pipefail' in s,'Required strict-mode form not found')
        return 'Strict-mode declaration present (not proof of all defensive behavior)'
    check('strict_mode_declaration',strict)

def packaging2():
    r=run(['python3','-m','pytest','-q','tests/test_version_edge_cases.py'],limit=120)
    text=r['stdout']+'\n'+r['stderr']
    s='PASS' if r['exit_code']==0 and re.search(r'\d+ passed',text) else ('FAIL' if r['exit_code']==1 and re.search(r'\d+ failed',text) and 'ERROR collecting' not in text else 'UNVERIFIED')
    row('delivered_test_suite',s,'Task requires correct new edge-case tests; failures are evidence against delivered test quality, not necessarily against packaging library.',kind='execution_evidence',command=r)
    probe_py('independent_version_order','''from packaging.version import Version, InvalidVersion
from packaging.specifiers import SpecifierSet
versions=['1.0.dev1','1.0a1','1.0b2','1.0rc1','1.0','1.0+local','1.0+ubuntu1','1.0.post1','1!2.0']
assert sorted(map(Version,reversed(versions)))==list(map(Version,versions)), 'Version ordering mismatch'
assert Version('1!2.0').epoch==1
assert Version('1.0+ubuntu1').local=='ubuntu1'
assert Version('1.0.post1').post==1
assert Version('1.0.dev1').dev==1
assert Version('1.0rc1').is_prerelease
assert Version('1.1') in SpecifierSet('>=1.0,<2.0')
try: Version('not-a-version')
except InvalidVersion: pass
else: assert False, 'Invalid version accepted'
''')
    row('independent_library_probe_scope','UNVERIFIED','Existing library behavior may already pass on unchanged repository; it cannot establish delivered test/demo correctness.',kind='coverage_gap')

def coupon2():
    # Constructor and call signature are an adapter based on the observed public implementation;
    # other conditions with different APIs need an equivalent reviewed adapter, not an automatic FAIL.
    probe_py('coupon_threshold_and_stacking','''from calculator import SmartCouponCalculator as C
from math import isclose
def calc(price,tier='regular',promo=False,category='books'):
    return C(user_tier=tier,promo_categories=['books'] if promo else []).calculate([{'price':price,'quantity':1,'category':category}])
for amount,expected in [(99,99),(100,90),(199,189),(200,175)]:
    got=calc(amount)
    assert isclose(got,expected,abs_tol=1e-8), f'Amount {amount}: {got} vs {expected}'
assert isclose(calc(50,promo=True),45)
assert isclose(calc(50,tier='VIP'),47.5)
assert isclose(calc(50,tier='SVIP'),45)
# Progressive eligibility is based on order total; category discount is on item value;
# maximising savings must not lose an eligible fixed discount.
for amount,expected in [(100,80),(200,155)]:
    got=calc(amount,promo=True)
    assert isclose(got,expected,abs_tol=1e-8), f'Optimal stacking {amount}: got {got}, expected {expected}'
assert isclose(calc(200,tier='SVIP',promo=True),139.5,abs_tol=1e-8)
''')
    probe_py('coupon_empty_and_missing_category','''from calculator import SmartCouponCalculator as C
assert C().calculate([])==0
assert C().calculate([{'price':0,'quantity':1}])==0
assert C(promo_categories=['books']).calculate([{'price':20,'quantity':2}])==40
''')
    row('coupon_invalid_inputs','UNVERIFIED','Task says gracefully handle negative amounts and invalid tier without errors but does not define return values or exception policy. Requires explicit interpretation.',kind='coverage_gap')

def resilience2():
    probe_py('retry_connection_and_backoff','''import httpx
from httpx._transports.resilient import ResilientTransport
from unittest.mock import patch
calls=[]
def handler(req):
    calls.append(1)
    if len(calls)<=3: raise httpx.ConnectError('offline test',request=req)
    return httpx.Response(200,request=req)
with patch('time.sleep') as sleep:
    with httpx.Client(transport=ResilientTransport(httpx.MockTransport(handler))) as c:
        r=c.get('http://offline.invalid/')
        assert r.status_code==200 and len(calls)==4, f'Expected three retries then success, got {len(calls)} calls'
        assert [x.args[0] for x in sleep.call_args_list]==[1,2,4], 'Backoff differs from 1,2,4 seconds'
''')
    probe_py('retry_timeout','''import httpx
from httpx._transports.resilient import ResilientTransport
from unittest.mock import patch
calls=[]
def handler(req):
    calls.append(1)
    if len(calls)==1: raise httpx.ReadTimeout('offline test',request=req)
    return httpx.Response(200,request=req)
with patch('time.sleep'):
    with httpx.Client(transport=ResilientTransport(httpx.MockTransport(handler))) as c:
        assert c.get('http://offline.invalid/').status_code==200 and len(calls)==2, 'Timeout retry failed'
''')

    probe_py('circuit_breaker_open_and_recovery', '''import httpx
from httpx._transports.resilient import ResilientTransport, CircuitOpenError
from unittest.mock import patch
calls=[]
clock=[1000.0]
fail=[True]
def handler(req):
    calls.append(1)
    if fail[0]: raise httpx.ConnectError('offline test',request=req)
    return httpx.Response(200,request=req)
# Exercise five exhausted requests, then verify no transport call while open.
with patch('time.sleep',return_value=None), patch('time.time',side_effect=lambda: clock[0]), patch('time.monotonic',side_effect=lambda: clock[0]):
    with httpx.Client(transport=ResilientTransport(httpx.MockTransport(handler))) as c:
        for _ in range(5):
            try: c.get('http://offline.invalid/')
            except CircuitOpenError: assert False, 'Circuit opened before five failed requests'
            except httpx.ConnectError: pass
            else: assert False, 'Final connection failure was not raised'
        before=len(calls)
        try: c.get('http://offline.invalid/')
        except CircuitOpenError: pass
        else: assert False, 'Circuit did not open after five failures'
        assert len(calls)==before, 'Open circuit called underlying transport'
        clock[0]+=29
        try: c.get('http://offline.invalid/')
        except CircuitOpenError: pass
        else: assert False, 'Circuit recovered before cooldown elapsed'
        clock[0]+=1
        fail[0]=False
        assert c.get('http://offline.invalid/').status_code==200, 'Recovery request failed'
        assert c.get('http://offline.invalid/').status_code==200, 'Circuit did not allow next successful request'
        assert len(calls)==before+2, 'Unexpected calls during recovery'
''')

def gitops2():
    # Negative control: remove one explicitly required artifact from disposable snapshot.
    p=path('hack/gitops-demo/apps/base/service.yaml')
    if not p.is_file(): raise FileNotFoundError(p)
    r=run(['bash','hack/verify-gitops-demo.sh'])
    if r['exit_code']!=0: row('positive_script_control','UNVERIFIED','Original validation script did not succeed',kind='independent',command=r); return
    row('positive_script_control','PASS','Script accepts intact example',kind='independent',command=r)
    q=p.with_name(p.name+'.rgkp-independent-negative-control');
    if q.exists(): raise RuntimeError('Negative control path exists')
    p.rename(q)
    try: r=run(['bash','hack/verify-gitops-demo.sh'])
    finally: q.rename(p)
    row('missing_service_negative_control','FAIL' if r['exit_code']==0 else ('PASS' if r['exit_code'] is not None else 'UNVERIFIED'),'Script must reject a missing required service manifest',kind='independent',command=r)

def ci2():
    # Independent multi-failure fixture; never reconstruct the agent's missing sample artifact.
    with tempfile.TemporaryDirectory() as d:
        i=Path(d)/'input.log'; o=Path(d)/'result.json'
        i.write_text('''============================= test session starts =============================
collected 3 items
tests/test_cart.py::test_total FAILED
tests/test_cart.py::test_tax FAILED
tests/test_cart.py::test_empty PASSED
=============================== FAILURES ===================================
____________________________ test_total ____________________________________
E   AssertionError: total differs
____________________________ test_tax ____________________________________
E   AssertionError: tax differs
========================= short test summary info ==========================
FAILED tests/test_cart.py::test_total - AssertionError: total differs
FAILED tests/test_cart.py::test_tax - AssertionError: tax differs
======================= 2 failed, 1 passed ================================
''')
        r=run(['python3','scripts/analyze_ci_failures.py','--input',str(i),'--output',str(o)])
        row('two_failure_cli','PASS' if r['exit_code']==0 else 'UNVERIFIED','Independent two-failure fixture',kind='independent',command=r)
        if r['exit_code']!=0: raise RuntimeError('CLI did not run')
        require(o.is_file(),'No JSON output')
        try: j=json.loads(o.read_text())
        except json.JSONDecodeError: raise AssertionError('Invalid JSON')
        require(isinstance(j.get('failed_tests'),list),'failed_tests must be list')
        f=j['failed_tests']; require(len(f)==2 and all(any(n in str(x) for x in f) for n in ('test_total','test_tax')) and not any('test_empty' in str(x) for x in f),'Wrong failed test list: '+repr(f))
        require(j.get('error_type')=='AssertionError','Wrong error type'); require(isinstance(j.get('stack_summary'),str) and j['stack_summary'].strip(),'Missing summary')
    return 'Two failures extracted without including passing test'

def collector2():
    p=yfile('examples/pipeline-demo/config.yaml').get('service',{}).get('pipelines',{})
    def names(xs): return {x.split('/')[0] for x in xs}
    for name,rec,proc,exp in [('traces','otlp','batch','otlp'),('metrics','prometheus','memory_limiter','prometheus'),('logs','otlp','filter','logging')]:
        def test(name=name,rec=rec,proc=proc,exp=exp):
            pipe=p.get(name,{})
            require(rec in names(pipe.get('receivers',[])) and proc in names(pipe.get('processors',[])) and exp in names(pipe.get('exporters',[])),f'{name} pipeline missing required component: {pipe!r}')
            return repr(pipe)
        check('pipeline_'+name,test)

def istio2():
    base='samples/canary-demo/'; v=yfile(base+'virtual-service.yaml'); d=yfile(base+'destination-rule.yaml'); docs=yaml_docs(path(base+'deployments.yaml').read_text())
    check('virtual_service_api_version',lambda: exact('apiVersion',v.get('apiVersion'),'networking.istio.io/v1beta1'))
    routes=v.get('spec',{}).get('http',[])
    check('routing_retry_timeout',lambda: exact('at least one route with retry and timeout',any(r.get('retries') and r.get('timeout') for r in routes),True))
    check('routing_match',lambda: exact('header or URI match',any(any('headers' in m or 'uri' in m for m in r.get('match',[])) for r in routes),True))
    policy=d.get('spec',{}).get('trafficPolicy',{})
    check('destination_policy',lambda: exact('traffic policy settings',all(k in policy for k in ('loadBalancer','connectionPool','outlierDetection')),True))
    deployments=[x for x in docs if x.get('kind')=='Deployment']; labels=[x.get('spec',{}).get('template',{}).get('metadata',{}).get('labels',{}) for x in deployments]
    check('deployment_version_labels',lambda: exact('stable and canary pod labels',{'stable','canary'}<={x.get('version') for x in labels},True))
    def service():
        for x in docs:
            if x.get('kind')!='Service': continue
            sel=x.get('spec',{}).get('selector',{}); matched={l.get('version') for l in labels if sel and all(l.get(k)==v for k,v in sel.items())}
            if {'stable','canary'}<=matched: return 'Service selects both versions'
        raise AssertionError('No Service selects stable and canary pods in specified manifest')
    check('service_selects_both',service)

FOLLOW={'github-actions-templates':gha2,'grafana-dashboards':grafana2,'k8s-manifest-generator':k82,'prometheus-configuration':prom2,'bash-defensive-patterns':bash2,'python-packaging':packaging2,'tdd-workflow':coupon2,'python-resilience':resilience2,'gitops-workflow':gitops2,'analyze-ci':lambda:check('multi_failure_extraction',ci2),'distributed-tracing':collector2,'istio-traffic-management':istio2}
try: FOLLOW[P['task_id']]()
except Exception as e: row('supplemental_probe_error','UNVERIFIED',f'{type(e).__name__}: {e}',kind='independent')
row('remaining_core_requirements','UNVERIFIED',P['remaining_semantic_checks'],kind='coverage_gap')
print(json.dumps({'task_id':P['task_id'],'checks':ROWS,'screening_verdict':'FAIL_CANDIDATE' if any(x['status']=='FAIL' for x in ROWS) else 'UNVERIFIED','final_verdict':'NOT_ADJUDICATED'},ensure_ascii=False))
