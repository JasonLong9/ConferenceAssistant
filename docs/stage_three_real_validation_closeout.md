# Stage Three B final closeout note

This closeout does not overwrite validation_03/04/05/06/07 and does not rerun any real model case.

## Scope propagation audit

`scope_label` was previously passed only to the evidence checker. The generator and semantic checker received question plus evidence metadata but did not receive the already parsed scope label. This was a confirmed request-context omission, not a proven cause of every Q04 failure.

The fix passes the same explicit scope to all three requests. The scope is caller supplied (`第二份纪要；meeting_id=meeting-154238` for the Q04 validation runner); it is not inferred from arbitrary meeting IDs and does not hardcode an answer. `meeting_id`, original question, retrieved chunk IDs/content, source version and chunk index remain present in evidence input.

## Existing run interpretation

- `validation_03`: Q04 answered once under the earlier prompt.
- `validation_04`: Q04 abstained twice because the model claimed only the first minutes was available; the run had no explicit parsed ordinal context.
- `validation_05`: Q04 again abstained after the adjacent-chunk and no-gain changes; Q02 was answered and Q10 stopped early. This repeated failure supports a model/context issue as a hypothesis, not a confirmed sole root cause.
- `validation_06`: three fixed Q04 attempts all failed: two unsupported scope claims were rejected by semantic checking and one empty-claims response caused a generation error.

No historical request body was reconstructed where it was not saved.

## Offline verification

`python -m unittest discover -s tests/rag` -> PASS, 48/48.

The new tests inspect the actual strings sent to the injected client and verify that both generator and semantic checker contain the explicit scope. Existing evidence, citation, meeting-filter, retry, and LangGraph tests remain covered.

## Known limitations

Q04 remains a known real-effect defect: fixed three-run validation did not produce an accepted answer. The normal-answer path and error-interception path must be reported separately; safe refusal is not task completion.

Q10 safe refusal and no-gain early termination were observed. A complete-range negative answer has not been validated. Q02 cross-chunk support succeeded in validation_05/07. Q07 preserved chunk-level seconds wording.

Stage Three A is complete. Stage Three B real integration is complete as an integration exercise, with the Q04/Q10 effect limitations above. The minutes' independent meeting identity remains unverified; no generalization evaluation was performed. All model and assistant review outputs remain non-human evidence and pending human acceptance.
