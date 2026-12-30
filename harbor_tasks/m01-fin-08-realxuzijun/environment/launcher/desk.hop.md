# Spec: Fee desk
Id: hopbench-m04
Goal: Close the books and deliver the statement queue.

## Inputs
- assignment % text  # Full desk instructions and standing terms

## Outputs
- outcome % text  # Outcome of the work

## Steps
1. [act free] Register the original fees
  - ← assignment
  + → handoff % text  # Your reply and any working notes needed later
  - tools: terminal  # Query the local workspace and database
  > Follow the first message. End this step after the initial register.

2. [ask] Receive the pricing statement
  + → release_message % text  # Clearing desk statement
  > Wait for the clearing desk's pricing statement.

3. [act free] Post the revised close
  - ← handoff, release_message
  + → pricing_handoff % text  # Your reply and working notes for the final turn
  - tools: terminal  # Query the same local workspace and database
  > Apply the pricing statement. Finish this step after checking the revised close.

4. [ask] Receive the release desk's decisions
  + → closing_message % text  # Release notice
  > Wait for the release desk to send the applications and delivery changes.

5. [act free] Process the exceptions and issue the statements
  - ← handoff, pricing_handoff, closing_message
  + → outcome % text  # Observed result
  - tools: terminal  # Query the same local workspace and database
  > Finish the assignment using the handoffs and the release notice.
