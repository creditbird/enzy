# Security Policy

## Supported Versions

Security updates are applied to the latest release on the `main` branch:

| Version | Supported |
| :--- | :--- |
| `0.1.x` (`main`) | Yes |

## Scope

We treat the following classes of bugs in **Enzy** (runtime modules and `enzy` CLI code generator) as security vulnerabilities:

- **HTTP Smuggling & Parser DoS**: Malformed HTTP/1.1 framing, `Transfer-Encoding: chunked` edge cases, slowloris partial requests, slow-reader stalls, pipelining starvation, or virtual-FD exhaustion causing CPU spin or service unavailability.
- **Authentication, Tenant Isolation & Rate-Limit Bypasses**: Constant-time token comparison flaws, cross-tenant scope confusion, or proxy-spoofed rate-limit escapes.
- **Generated Validator & Typed SQL Escapes**: Generated JSON schema validators accepting out-of-contract payloads, SQL parameter binding mismatches, or bypassed multi-tenant filter checks in compile-time SQL verification.
- **Region Bounds & Capability Escalation**: Any generated or runtime `.rul` code causing unexpected fail-closed traps (`70..=76`) on untrusted network input or requiring broader `CapabilityMask` bits than documented.

## Reporting a Vulnerability

**Please do NOT report security vulnerabilities through public GitHub Issues or Discussions.**

Report privately through one of these channels:

1. **GitHub Private Vulnerability Reporting (Preferred)**:
   Submit a private advisory at [https://github.com/creditbird/enzy/security/advisories/new](https://github.com/creditbird/enzy/security/advisories/new).
2. **Direct Maintainer Email**:
   Email `contact@creditbirdtech.com` with subject `[ENZY SECURITY] <brief summary>`.

Please include reproduction steps, affected module or CLI command, and `rul --version` output.

## Response Timeline

- **Initial acknowledgment**: within 48 hours.
- **Triage & coordinated fix**: within 7 days for critical vulnerabilities, followed by a security release and advisory credit.
