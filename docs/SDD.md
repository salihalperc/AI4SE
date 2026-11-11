# Software Design Description (SDD)

Mutation-Guided LLM Unit Test Generation — structured in the spirit of IEEE 1016.
Status: **skeleton** (headings plus the M2 loop diagram; content is filled in milestone M8).

## 1. Introduction
### 1.1 Purpose
### 1.2 Scope
### 1.3 Definitions and References

## 2. System Overview

## 3. Architectural Design
### 3.1 Component Diagram
### 3.2 Module Decomposition (subjects, mutation, llm, validate, generators, experiment, analysis)

## 4. Detailed Design
### 4.1 Mutation-Guided Loop (M2)

Budget accounting follows decision D1: every LLM call, including repairs, counts toward B.

```mermaid
flowchart TD
    A[CUT: solution.py] --> B["Initial suite (as in M1)<br/>1 LLM call"]
    B --> V0["Validate each test:<br/>parse, AST allowlist, pass on original"]
    V0 --> C["Run mutmut on current suite"]
    C --> D{"Survivors and<br/>budget left?"}
    D -- no --> Z[Final test suite + JSON summary]
    D -- yes --> E["Pick up to k survivors<br/>(seeded random)"]
    E --> F["Ask LLM for ONE test per survivor:<br/>original code + mutant diff + current tests"]
    F --> G["Validate: parse, AST allowlist,<br/>pass on original, fail on target mutant"]
    G --> H{Valid?}
    H -- "no, retries < r and budget left" --> R["Repair prompt with error message"]
    R --> G
    H -- "passes on original,<br/>misses target" --> K["Keep, log 'missed target'"]
    H -- yes --> K2["Keep, log 'accepted'"]
    H -- "no, out of retries" --> X["Drop, log reason"]
    K --> N{"All picked survivors<br/>handled?"}
    K2 --> N
    X --> N
    N -- no --> F
    N -- yes --> C
```

### 4.2 M1 Baseline
### 4.3 Validation and Sandbox
### 4.4 LLM Layer and DTO Schemas
### 4.5 Mutation Runner
### 4.6 Experiment Runner and Metrics
### 4.7 Analysis

## 5. Data Design
### 5.1 Workspace Layout
### 5.2 Result and Log Formats (JSONL)

## 6. Security Design
### 6.1 Threat Model (untrusted generated tests, prompt injection)
### 6.2 AST Allowlist
### 6.3 Sandboxed Execution

## 7. Sequence Diagrams

## 8. Traceability to Requirements
