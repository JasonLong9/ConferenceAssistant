"""One-off stage-three B execution record, not an application feature."""
import sys
from pathlib import Path
ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
import os, json, shutil, tempfile, hashlib, urllib.request, urllib.error
from datetime import datetime, timezone
from dotenv import load_dotenv
from meeting_rag.real_agent import DeepSeekJSON, build_real_graph, open_production_service
from scripts.validate_real_stage_three import hashes

OUT = ROOT / 'integration_runs/stage_three_b/validation_07.json'
MD = OUT.with_suffix('.md')
if OUT.exists() or MD.exists():
    raise FileExistsError('refusing to overwrite validation record')
os.chdir(ROOT)
load_dotenv(ROOT / '.env', override=False)
now = lambda: datetime.now(timezone.utc).isoformat()
questions = {q['id']: q for q in [json.loads(line) for line in Path('annotations/stage_two_v1/questions.ai_proposed.jsonl').read_text(encoding='utf-8').splitlines() if line.strip()]}
order = ['Q02', 'Q07', 'Q10']
record = {'started_at':now(), 'command':[sys.executable]+sys.argv, 'credential_configured':bool(os.getenv('DEEPSEEK_API_KEY')), 'credential_loading':'existing python-dotenv; explicit .env load; override=False', 'execution_path':'compiled LangGraph using existing build_real_graph', 'protected_before':hashes(), 'cases':[], 'limitations':['Minutes independent meeting identities unverified; not a second trusted meeting or cross-meeting generalization.', 'Model verdicts and AI-assisted review are not human acceptance.', 'Chunk times are not speech duration or word alignment. Q10 refusal scope is frozen excerpts only.'], 'model':{'name':'deepseek-chat','temperature':0,'timeout_seconds':60}, 'code_sha256':{p:hashlib.sha256(Path(p).read_bytes()).hexdigest() for p in ['meeting_rag/agent.py','meeting_rag/real_agent.py','integration_runs/stage_three_b/run_validation_07.py']}}
original_urlopen = urllib.request.urlopen
http_events = []
def observed_urlopen(*args, **kwargs):
    try:
        return original_urlopen(*args, **kwargs)
    except urllib.error.HTTPError as exc:
        http_events.append({'http_status':exc.code})
        raise
    except Exception as exc:
        http_events.append({'transport_exception':type(exc).__name__})
        raise
urllib.request.urlopen = observed_urlopen
class RecordedClient(DeepSeekJSON):
    def __init__(self, case):
        super().__init__()
        self.case=case
    def complete_json(self, system, user):
        phase = 'evidence_check' if 'sufficient:' in system else ('generate' if 'claims:' in system else 'semantic_check')
        event = {'node':phase,'started_at':now()}
        self.case['model_calls'].append(event)
        start = len(http_events)
        print(json.dumps({'case':self.case['question_id'],'node':phase,'event':'started'}), flush=True)
        try:
            result=super().complete_json(system,user)
            event.update(status='completed',response=result)
            return result
        except Exception as exc:
            event.update(status='failed',failure_type=type(exc).__name__,failure_reason=str(exc) if isinstance(exc,RuntimeError) else 'structured response parsing or schema failure', transport=http_events[start:])
            raise
        finally:
            event['finished_at']=now()
            print(json.dumps({'case':self.case['question_id'],'node':phase,'event':event.get('status')}), flush=True)

def save():
    record['protected_after']=hashes()
    record['protected_unchanged']=record['protected_before']==record['protected_after']
    record['updated_at']=now()
    OUT.write_text(json.dumps(record,ensure_ascii=False,indent=2),encoding='utf-8')

services={}
gate=False
try:
    for index, qid in enumerate(order):
        q=questions[qid]
        case={'question_id':qid,'question':q['question'],'meeting_id':q['meeting_id'],'expected_behavior':q['expected_behavior'],'expected_chunk_ids':q['relevant_chunk_ids'],'expected_annotation_status':q['annotation_status'],'human_outcome_review':'pending','ai_review':'not human acceptance','status':'not_executed','retrieved':[],'actual_answer':None,'citations':[],'citation_checks':[],'evidence_sufficient':None,'evidence_reason':None,'retry_count':None,'trace':[],'model_calls':[]}
        record['cases'].append(case)
        if not record['credential_configured'] or (index and not gate):
            case.update(status='not_executed_blocked',failure_reason='credential_missing' if not record['credential_configured'] else 'first_case_gate_not_completed')
            save()
            continue
        directory='.rag-real' if q['meeting_id']=='real-arbitration-excerpt' else '.rag-data'
        case['production_index_source']=directory
        try:
            if directory not in services:
                temporary=Path(tempfile.mkdtemp(prefix='conference-stage-three-b-'))
                target=temporary/directory
                shutil.copytree(directory,target)
                case['temporary_production_copy']=str(target)
                services[directory]=open_production_service(str(target))
            client=RecordedClient(case)
            graph=build_real_graph(services[directory],client,scope_label=('第二份纪要；meeting_id=meeting-154238' if qid == 'Q04' else None))
            state=graph.invoke({'question':q['question'],'meeting_id':q['meeting_id'],'retry_count':0,'status':'running','trace':[]},config={'recursion_limit':40})
            case.update({key:state.get(key) for key in ['status','evidence_sufficient','evidence_reason','retry_count','trace','failure_reason','retrieval_error','generation_error']})
            case.update(actual_answer=state.get('answer'),citations=state.get('citations',[]),citation_checks=state.get('citation_checks',[]),retrieved=state.get('retrieval_results',[]),claims=state.get('_claims',[]))
            if index==0:
                completed={e['node'] for e in case['model_calls'] if e.get('status')=='completed'}
                gate={'evidence_check','generate','semantic_check'}.issubset(completed) and not any(e.get('status')=='failed' for e in case['model_calls'])
                record['single_evidence_gate_completed']=gate
        except Exception as exc:
            case.update(status='error',failure_reason=type(exc).__name__)
        save()
        print(json.dumps({'case':qid,'status':case['status'],'retry_count':case['retry_count'],'gate_completed':gate}),flush=True)
finally:
    for service in services.values():
        service.close()
    record['finished_at']=now()
    save()
    def cell(value):
        return str(value).replace('|','\\|').replace('\n','<br>')
    lines=['# Stage Three B: Human Review Sheet','', 'New machine outcomes below are pending human review. Prior reviewed expectations do not constitute acceptance of these answers.','', 'Minutes identities remain unverified; do not count them as a second trusted meeting. Chunk times are only chunk boundaries.','', '| Case | Question / scope | Expected | Actual answer | Status / retries | Human review |','| --- | --- | --- | --- | --- | --- |']
    for c in record['cases']:
        lines.append('| '+ ' | '.join(map(cell,[c['question_id'],c['question']+' / '+str(c['meeting_id']),c['expected_behavior']+' '+','.join(c['expected_chunk_ids']),c['actual_answer'],str(c['status'])+' / '+str(c['retry_count']),'pending']))+' |')
    for c in record['cases']:
        lines+=['', '## '+c['question_id'], '', 'Evidence judgment: '+cell(c['evidence_sufficient'])+'; '+cell(c['evidence_reason']), '', 'Failure: '+cell(c.get('failure_reason')), '', 'Citations: '+cell(c['citations']), '', 'Semantic checks (machine only): '+cell(json.dumps(c['citation_checks'],ensure_ascii=False)), '', '### Actual retrieved source text (local review only)']
        for d in c['retrieved']:
            lines+=['', 'Chunk `'+d['chunk_id']+'`; source `'+str(d.get('source_type'))+'`; speaker `'+str(d.get('speaker_id'))+'`; meeting `'+str(d.get('meeting_id'))+'`; chunk time '+str(d.get('start_time'))+'..'+str(d.get('end_time')), '', str(d.get('content',''))]
        lines+=['', 'Human checklist: compare each claim with its cited text; check completeness, meeting scope, speaker-label/identity distinction and chunk time semantics. For Q10 verify excerpt-limited refusal only. Do not copy model support verdicts into human acceptance.']
    lines+=['','Protected before/after SHA256 identical: '+str(record['protected_unchanged'])+'. Exact hashes and model-call events are in the adjacent JSON.']
    MD.write_text('\n'.join(lines)+'\n',encoding='utf-8')
print(json.dumps({'output':str(OUT),'protected_unchanged':record['protected_unchanged'],'cases':[{k:c.get(k) for k in ['question_id','status','retry_count','failure_reason']} for c in record['cases']]}),flush=True)



