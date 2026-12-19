# Third-party software

The locally served LiveKit browser client is distributed under its included
Apache 2.0 licence at `static/vendor/livekit/LICENSE`. It was copied from the existing
project's verified official client asset, with SHA-256:

```text
fb646f2260d84f91238d0a2dc10726c456631d6a26c7cafc43cfee5959b4d31d
```

Python dependencies are listed in `requirements.txt`. The MFA enrollment QR
code is generated server-side with segno (BSD 3-Clause licence, no transitive
dependencies on Python 3.10+). This project is independent
of MEDBRIDGE and does not import its application modules.
