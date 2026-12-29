# Tasks

## High Priority

- [x] API authentication (API keys)
- [x] Rate limits for each client IP address
- [ ] Rate limit for each API key (issue 27)
- [ ] Limit for the duration of an upload (issue 27)
- [x] Health check endpoints (`/health`, `/metrics`)
- [x] Input validation for URLs and files

## Medium Priority

- [ ] Progress through a WebSocket. `GET /api/v1/jobs/{job_id}` already returns the progress
- [x] Queue and job status for separations
- [ ] Add batch processing capabilities
- [x] Metrics (`/metrics`) and request IDs in the log

## Low Priority

- [x] Web UI for API interaction (`/ui`)
- [ ] Additional audio format support
- [ ] Custom Demucs model training integration
- [ ] Advanced metadata extraction

## Documentation

- [x] CodeAgent Kit integration
- [x] API security documentation (`security.md`)
- [x] Production deployment guide (`DEPLOYMENT.md`)
- [x] OpenAPI schema (`openapi.json`)
- [ ] Performance tuning guide

## Technical Debt

- [ ] Add comprehensive error handling
- [ ] Improve logging structure and levels
- [ ] Add integration tests (unit tests exist in `tests/`)
- [ ] Code coverage reporting
- [x] CI (tests, lint, audit, Docker build, Nginx check)

## Infrastructure

- [ ] HTTPS/SSL configuration
- [ ] Load balancer configuration
- [ ] Monitoring and alerting setup
- [ ] Backup and recovery procedures
