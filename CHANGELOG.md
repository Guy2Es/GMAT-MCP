# Changelog

## 0.1.0
- Declarative Mission Spec (Pydantic) compiled to GMAT scripts and run in an isolated worker (local or Docker).
- 38 MCP tools: spacecraft, propagation (Jn harmonics, third bodies, drag, SRP), impulsive and finite burns, GMAT differential-corrector targeting, about 50 GMAT quantities, event stops, plots, exports, analytic calculations.
- Central body Earth or Luna (LP165P / GRGM900C gravity).
- Long runs continue in the background; the mission being built is saved to disk; each command only flies what it adds.
