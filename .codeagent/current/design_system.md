# Design System

## Project paths and deployment context

**UI State**: One web page at `/ui` (`app/ui/index.html`), without a framework or a build step  
**API Documentation**: Auto-generated via FastAPI at `/docs` (only when `DEBUG=true`), and `openapi.json` in the repository  
**Client Interface**: The web page and HTTP clients use the same REST API  

## Current Design Philosophy

The Music Tools API follows an API-first design approach:

- **REST API**: Clean, RESTful endpoint structure
- **OpenAPI Documentation**: Auto-generated interactive documentation
- **JSON Responses**: Consistent response format across all endpoints
- **Error Handling**: Structured error responses with appropriate HTTP status codes

## API Design Patterns

### Endpoint Structure
- **Base Path**: `/api/v1/`
- **Resource-Based**: `/youtube-to-mp3`, `/separate-stems`
- **Action-Oriented**: Clear endpoint purposes

### Response Format
Success responses use a flat model per route. Example: `YouTubeToMP3Response` in `app/models/responses.py`. The model has `success`, and the fields for that route.

### Error Format
Most errors use FastAPI's `detail` field:
```json
{
  "detail": "Error description"
}
```
Pipeline failures (download, separation) return the same body shape as a success, with `success: false` and an `error` string. The status code gives the cause (422, 500, 502, 503, 504). The rate limit (429) and the request time limit (504) use `error`. `openapi.json` lists the errors of each route.

## Web Page

- **Flow**: one column with three steps: the source, the song, the stems.
- **Signal path**: one line connects the steps and divides into one line for each stem. The colored part shows the progress of the job.
- **Color**: each stem has its own color (`--vocals`, `--drums`, `--bass`, `--other`). Other colors are only for errors and the focus outline. The page has a light and a dark theme.
- **Player**: sync-stem-player plays all stems together, in a sandboxed frame. The stems have the same hues in the player and on the page. A song longer than 12 minutes has one simple player for each stem, because the decoded audio uses much memory.
- **Key**: the browser keeps the API key until the tab closes, or longer if the user selects "Remember".

## Documentation Design

- **Interactive API Docs**: FastAPI Swagger UI at `/docs` (only when `DEBUG=true`)
- **Examples**: Comprehensive curl and Python client examples
- **Progressive Disclosure**: Basic to advanced usage patterns
