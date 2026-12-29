# Project History

Entries are added in reverse chronological order.

Format:
- Date
- Summary
- Key changes
- Impact
- Deployment / ops notes
- Follow-ups

## 2026-12-29 - Queue, stored results and OpenAPI schema

**Summary**: Six features, an installation with Docker only, and a complete OpenAPI schema (pull requests 41 to 50). `CHANGELOG.md` has the details.

**Key changes**:
- A queue for separations with progress, stored results, and a Demucs process that stays loaded
- A request ID, a storage limit, and a bit rate setting for MP3 stems
- `openapi.json` with the errors of each route

**Impact**:
- The responses have the new field `cached`. The installation without Docker is removed.

**Follow-ups**:
- A limit for the duration of an upload, and a rate limit for each API key (issue 27)

## 2026-02-02 - CodeAgent Kit Integration

**Summary**: Embedded CodeAgent Kit for AI-assisted development workflow

**Key changes**:
- Added `.codeagent/` directory structure
- Integrated prompts for documentation, implementation, planning
- Project state tracking system in `.codeagent/current/`
- Documentation templates and AI workflow tools

**Impact**: 
- Improved development workflow with AI assistance
- Standardized project documentation approach
- Better task management and project context tracking

**Deployment / ops notes**: 
- No deployment changes required
- `.codeagent/` directory committed to repository
- Ready for AI-assisted development sessions

**Follow-ups**: 
- Maintain project documentation using CodeAgent prompts
- Utilize planning and implementation templates for future features

