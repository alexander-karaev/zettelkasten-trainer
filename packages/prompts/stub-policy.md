# Stub Prompt Policy

The stub model adapter is deterministic and local. It does not send prompts, notes, answers, or tutor messages to any external provider.

Logical roles:

- `evaluator`: returns a schema-shaped assessment from answer text.
- `question_generator`: returns one direct prepared question.
- `tutor`: streams fixed local text chunks.

This policy exists so every stub artifact can record a prompt revision: `stub-prompts/v1`.

