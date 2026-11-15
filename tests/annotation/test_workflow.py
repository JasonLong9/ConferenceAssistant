"""Constructed labels here test validation rules; they are NOT human ground truth."""
import copy
import html
import json
import tempfile
import unittest
from html.parser import HTMLParser
from pathlib import Path

from jsonschema import Draft202012Validator

from evaluation.schema import SCHEMA_PATH, load_corpus, read_questions, validate_questions
from scripts.prepare_annotation_workbook import render_workbook, write_new_or_identical

ROOT=Path(__file__).resolve().parents[2]


class PreParser(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.current=None
        self.text=[]
        self.chunks={}
    def handle_starttag(self,tag,attrs):
        if tag=='pre':
            self.current=dict(attrs)['data-chunk-id']
            self.text=[]
    def handle_data(self,data):
        if self.current is not None:
            self.text.append(data)
    def handle_endtag(self,tag):
        if tag=='pre':
            self.chunks[self.current]=''.join(self.text)
            self.current=None


class WorkflowTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.manifest,cls.chunks=load_corpus(ROOT/'eval_data/stage_two_v1')
        cls.template=json.loads((ROOT/'annotations/stage_two_v1/question.template.json').read_text(encoding='utf-8'))

    def label(self,meeting=None):
        q=copy.deepcopy(self.template)
        scope=[c['chunk_id'] for c in self.chunks if meeting is None or c['meeting_id']==meeting]
        q.update(id='synthetic_test_only',question='构造的校验输入，不是人工题目',meeting_id=meeting,
            annotation_status='reviewed',expected_behavior='answer',relevant_chunk_ids=scope[:2],
            reviewed_chunk_ids=scope,reviewer='test fixture',review_notes='synthetic rule test only',
            uncertainty='none',limitations_acknowledged=True,split='dev')
        return q

    def check(self,q,require=False):
        return validate_questions([q],self.manifest,self.chunks,require)

    def test_schema_is_valid_and_template_remains_draft(self):
        Draft202012Validator.check_schema(json.loads(SCHEMA_PATH.read_text(encoding='utf-8')))
        self.assertTrue(self.check(self.template)['valid'])
        self.assertFalse(self.check(self.template,True)['valid'])
        self.assertFalse(self.check(self.template)['formal_ready'])

    def test_empty_draft_is_valid_but_not_formal(self):
        labels=[]
        self.assertEqual(labels,[])
        self.assertTrue(validate_questions(labels,self.manifest,self.chunks)['valid'])
        self.assertFalse(validate_questions(labels,self.manifest,self.chunks,True)['valid'])

    def test_candidate_drafts_are_not_formal_labels(self):
        labels=read_questions(ROOT/'annotations/stage_two_v1/questions.draft.jsonl')
        self.assertEqual([q['id'] for q in labels],[f'Q{i:02}' for i in range(1,11)])
        self.assertTrue(validate_questions(labels,self.manifest,self.chunks)['valid'])
        self.assertFalse(validate_questions(labels,self.manifest,self.chunks,True)['valid'])
        self.assertTrue(all(q['annotation_status']=='needs_review' and q['reviewer']==''
                            and q['reviewed_chunk_ids']==[] and q['split']=='unassigned'
                            for q in labels))

    def test_global_requires_reviewing_all_nine(self):
        q=self.label()
        self.assertTrue(self.check(q,True)['valid'])
        self.assertEqual(len(q['reviewed_chunk_ids']),9)
        q['reviewed_chunk_ids']=q['relevant_chunk_ids']
        self.assertFalse(self.check(q)['valid'])

    def test_meeting_scope_allows_multiple_and_rejects_cross_scope(self):
        q=self.label('meeting-134939')
        self.assertEqual(len(q['reviewed_chunk_ids']),3)
        self.assertTrue(self.check(q,True)['valid'])
        q['relevant_chunk_ids'].append(next(c['chunk_id'] for c in self.chunks if c['meeting_id']!='meeting-134939'))
        self.assertIn('crosses meeting filter',' '.join(self.check(q)['errors']))

    def test_id_category_scope_behavior_and_fingerprint_validation(self):
        for key,value in [('id','bad id'),('category','made_up'),('meeting_id','absent'),
                          ('expected_behavior','maybe'),('corpus_fingerprint','0'*64),
                          ('relevant_chunk_ids',['nonexistent']),('relevant_chunk_ids',[]),
                          ('reviewed_chunk_ids',['nonexistent']),('split','unassigned')]:
            with self.subTest(key=key,value=value):
                q=self.label();q[key]=value
                self.assertFalse(self.check(q)['valid'])

    def test_duplicate_questions_and_duplicate_evidence_rejected(self):
        q=self.label()
        self.assertFalse(validate_questions([q,q],self.manifest,self.chunks)['valid'])
        q['relevant_chunk_ids']*=2
        self.assertFalse(self.check(q)['valid'])

    def test_refusal_needs_full_scope_and_missing_evidence_notes(self):
        q=self.label()
        q.update(category='unanswerable',expected_behavior='refuse',relevant_chunk_ids=[],
                 evidence_missing_notes='Test-only missing evidence explanation; not a real label')
        self.assertTrue(self.check(q,True)['valid'])
        q['reviewed_chunk_ids']=q['reviewed_chunk_ids'][:1]
        self.assertFalse(self.check(q)['valid'])
        q=self.label();q.update(category='unanswerable',expected_behavior='refuse',relevant_chunk_ids=[])
        self.assertFalse(self.check(q)['valid'])

    def test_uncertainty_and_review_attestation(self):
        for key,value in [('uncertainty','ambiguous'),('reviewer',' '),('review_notes',''),
                          ('limitations_acknowledged',False),('expected_behavior','undetermined')]:
            q=self.label();q[key]=value
            self.assertFalse(self.check(q)['valid'])
        q=self.label();q.update(annotation_status='needs_review',uncertainty='similar_meetings',uncertainty_notes='人工需比对相似纪要')
        self.assertTrue(self.check(q)['valid'])
        self.assertFalse(self.check(q,True)['valid'])

    def test_category_scope_and_behavior_consistency(self):
        q=self.label('meeting-134939');q['category']='cross_meeting'
        self.assertFalse(self.check(q)['valid'])
        q=self.label();q['category']='unanswerable'
        self.assertFalse(self.check(q)['valid'])

    def test_worksheet_preserves_all_original_text_and_metadata(self):
        text=render_workbook(self.manifest,self.chunks)
        parser=PreParser();parser.feed(text)
        self.assertEqual(parser.chunks,{c['chunk_id']:c['content'] for c in self.chunks})
        for c in self.chunks:
            for key in ('chunk_id','meeting_id','meeting_name','source_type','start_time','end_time'):
                self.assertIn(html.escape(str(c[key]) if c[key] is not None else 'null',quote=True),text)

    def test_html_escapes_text_instead_of_executing_it(self):
        chunks=copy.deepcopy(self.chunks)
        chunks[0]['content']='<script>alert("x")</script>\n&原文'
        text=render_workbook(self.manifest,chunks)
        self.assertNotIn('<script>',text)
        parser=PreParser();parser.feed(text)
        self.assertEqual(parser.chunks[chunks[0]['chunk_id']],chunks[0]['content'])

    def test_generated_workbook_matches_frozen_chunks(self):
        workbook=ROOT/'annotations/stage_two_v1/workbook.html'
        self.assertEqual(workbook.read_text(encoding='utf-8'),render_workbook(self.manifest,self.chunks))
        parser=PreParser();parser.feed(workbook.read_text(encoding='utf-8'))
        self.assertEqual(parser.chunks,{c['chunk_id']:c['content'] for c in self.chunks})

    def test_non_overwrite_and_bad_jsonl(self):
        with tempfile.TemporaryDirectory() as tmp:
            path=Path(tmp)/'file'
            write_new_or_identical(path,'same')
            write_new_or_identical(path,'same')
            with self.assertRaises(ValueError): write_new_or_identical(path,'different')
            path.write_text('{bad JSON}',encoding='utf-8')
            with self.assertRaisesRegex(ValueError,'line 1'):read_questions(path)

    def test_tampered_frozen_corpus_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            path=Path(tmp)
            manifest=copy.deepcopy(self.manifest)
            manifest['corpus_fingerprint']='0'*64
            (path/'manifest.json').write_text(json.dumps(manifest),encoding='utf-8')
            (path/'chunks.jsonl').write_bytes((ROOT/'eval_data/stage_two_v1/chunks.jsonl').read_bytes())
            with self.assertRaisesRegex(ValueError,'fingerprint'):load_corpus(path)
            (path/'chunks.jsonl').write_text('changed',encoding='utf-8')
            with self.assertRaisesRegex(ValueError,'hash mismatch'):load_corpus(path)


if __name__=='__main__':unittest.main()
