# Spec: Desk task
Id: hopbench-m06-fin-15-dhtaaa123
Goal: Archive 12 monthly 2024 Treasury curves with parser crash rollbacks and transport retries.

## Inputs
- assignment % text  # Full task instructions and standing rules

## Outputs
- outcome % text  # Outcome of the work

## Steps
1. [act free] Complete turn one
  - ← assignment
  + → handoff % text  # Your reply and any working notes needed later
  - tools: terminal  # Query /workspace and the local desk register
  > Follow the first message. End this step after turn one commits.

2. [ask] Receive the turn two notice
  + → release_message % text  # Released turn two notice
  > Wait for the turn two notice.

3. [act free] Complete turn two
  - ← handoff, release_message
  + → pricing_handoff % text  # Your reply and notes for turn three
  - tools: terminal  # Query /workspace and the local desk register
  > Apply the turn two notice and stop once turn two commits.

4. [ask] Receive the turn three notice
  + → closing_message % text  # Released turn three notice
  > Wait for the final turn notice.

5. [act free] Complete final processing and file report
  - ← handoff, pricing_handoff, closing_message
  + → outcome % text  # Observed result
  - tools: terminal  # Query /workspace and the local desk register
  > Finish the assignment using the handoffs and final notice.
