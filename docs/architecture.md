# Architecture

```text
User / Client
     |
     v
ADK Agent / Coordinator
     |
     +--> Decision layer --------> Gemini Decision 2
     |
     +--> Cost layer ------------> Agent Gateway token policies
     |
     +--> Control layer ---------> Agent Gateway semantic governance
     |
     +--> Observe layer ---------> telemetry / logs / traces / metrics
     |
     +--> Approval layer --------> human-in-the-loop gate
     |
     v
Tools / MCP / downstream agents / models
```

The lab will evolve module-by-module while preserving one integrated production-governance story.
