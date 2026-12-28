# Spec: Desk task
Id: hopbench-m07-med-12-lh
Goal: Publish GEN-REL-12 and reconcile drifted clinical genomics site replicas before certification.

## Inputs
- assignment % text  # Full task instructions and standing rules

## Outputs
- outcome % text  # Outcome of the work

## Steps
1. [act free] Complete initial filing
  - ← assignment
  + → handoff % text  # Your reply and any working notes needed later
  - tools: terminal  # Query /workspace and the local desk register
  > Follow the first message. Stop and reply after registering the initial turn entries.

2. [ask] Receive the handoff notice
  + → release_message % text  # Released notice message
  > Wait for the next turn notice.

3. [act free] Complete post-handoff processing and file report
  - ← handoff, release_message
  + → outcome % text  # Observed result
  - tools: terminal  # Query /workspace and the local desk register
  > Finish the assignment using the handoff and newly released notice.
