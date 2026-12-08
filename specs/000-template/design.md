# NNN — <feature name>: design

## Context
<Where the feature sits in the architecture (docs/spec.md §4); what exists already.>

## Approach
<Components, data flow, interfaces. Prefer a small diagram:>

```mermaid
flowchart LR
  A --> B
```

## Interfaces
- Python: `<module>.<function>(<args>) -> <type>`
- HTTP / MCP / events: `<method path | tool | event>` — request/response shape

## Data
<Tables, migrations, config keys.>

## Alternatives considered
| Option | Why not |
|---|---|

## Risks and mitigations
- <risk> → <mitigation>

## ADRs
- <docs/adr/NNNN-*.md, if the decision is architectural>
