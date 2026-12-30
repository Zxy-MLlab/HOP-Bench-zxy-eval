# Spec: M01 Multi-Stage Financial Operations Loop
Id: hopbench-m01-multi
Goal: Execute all three gated operational stages accurately and terminate cleanly.

## Inputs
- assignment % text  # Full operational rules and Stage 1 instructions

## Outputs
- outcome % text  # Final settlement summary

## Steps
1. [act free] Complete Stage 1 operations and commit initial state
  - ← assignment
  + → stage1_handoff % text  # Stage 1 handoff summary
  - tools: terminal
  > Follow the operational rules for Stage 1. Commit Stage 1 state and finish this turn cleanly.

2. [ask] Receive Stage 2 asynchronous desk notice
  + → stage2_message % text  # Stage 2 notice
  > Wait for the host desk to release Stage 2.

3. [act free] Complete Stage 2 reconciliation and commit updates
  - ← stage1_handoff, stage2_message
  + → stage2_handoff % text  # Stage 2 handoff summary
  - tools: terminal
  > Apply Stage 2 updates, handle exceptions/quarantines, and finish this turn cleanly.

4. [ask] Receive Stage 3 final settlement notice
  + → stage3_message % text  # Stage 3 final notice
  > Wait for the host desk to release Stage 3.

5. [act free] Complete Stage 3 convergence and write final report
  - ← stage1_handoff, stage2_handoff, stage3_message
  + → outcome % text  # Final delivery confirmation
  - tools: terminal
  > Complete final convergence, close the register, write the deliverable JSON, and stop cleanly.
