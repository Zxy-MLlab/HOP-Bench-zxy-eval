# Spec: M01 Single-Stage Baseline Operations
Id: hopbench-m01-single
Goal: Execute the complete financial operations workflow and deliver the verified report.

## Inputs
- assignment % text  # Complete operational rules and schema

## Outputs
- outcome % text  # Final settlement summary

## Steps
1. [act free] Complete the workflow and write the final report
  - ← assignment
  + → outcome % text  # Final delivery confirmation
  - tools: terminal
  > Execute all required operational steps and deliver the final verified report.
