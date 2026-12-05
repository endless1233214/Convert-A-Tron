# FFmpeg runtime prerequisite

Canonical lists Ubuntu 26.04 as vulnerable to CVE-2026-8461. FFmpeg lists the upstream fix in 8.0.3 and 8.1.2. This candidate uses the signed 8.1.4 release. The build verifies the published signing fingerprint and the pinned archive SHA-256 before compiling. [Ubuntu CVE record](https://ubuntu.com/security/CVE-2026-8461) · [FFmpeg fixes](https://ffmpeg.org/security.html) · [Release and signing key](https://ffmpeg.org/download.html)

Both executables use the private shared objects under /opt/ffmpeg. The image build omits Ubuntu FFmpeg, and the native qualification checks the executable paths, versions, loaded library paths and absence of fallback packages. Landlock permits read and execute access to the dedicated binary and library directories. The application still restricts input demuxers and protocols and runs both commands with the existing network, scratch and process limits.

Build from the repository with `docker build -t convert-a-tron:005a .` on each target architecture. The Dockerfile pins the Ubuntu base digest. The build script pins and authenticates upstream source and records its configure flags. Ubuntu supplies the installed system dependencies from signed APT repositories, whose package versions can change. Candidate image digests and SBOMs bind the exact realized build.

FFmpeg is built under GPL-2.0-or-later because Convert-A-Tron uses libx264. The image includes the corresponding unmodified source archive, its signature, the GPL text and the build script in /opt/ffmpeg/share/ffmpeg-source. The native scan continues to cover distro libraries, and the image SBOM includes the upstream version and source fingerprint. Review scanner recognition of the upstream component independently of distro package verdicts.

Poppler CVE-2026-93653 remains open in the PDF raster path. Review all reachable parser findings against the fresh candidate scan before production sign-off. [Ubuntu Poppler CVE record](https://ubuntu.com/security/CVE-2026-93653)
