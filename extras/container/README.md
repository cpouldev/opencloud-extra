# Container build and verification

`Dockerfile.extra` builds the downstream Go source and the pinned Web source with
the native gallery patch, then installs the renderer in an Alpine 3.24 runtime.
It supports native `linux/amd64` and `linux/arm64` builds. Run from the repository root:

```sh
docker build -f Dockerfile.extra \
  --build-arg VERSION=8.0.1-extra.4 \
  --build-arg REVISION="$(git rev-parse HEAD)" \
  -t opencloud-extra:local .
docker run --rm --network none \
  --entrypoint /usr/local/bin/opencloud-extra-smoke opencloud-extra:local
```

The default `final` stage preserves the official image's user 1000, persistent
directories `/var/lib/opencloud` and `/etc/opencloud`, port 9200, and
`opencloud server` entrypoint. The upstream Dockerfile is unchanged.

The following targets shorten focused checks:

| Target | Purpose |
| --- | --- |
| `runtime-deps` | Converter libraries and executables |
| `runtime` | Converters, renderer, and smoke command; no OpenCloud binary |
| `extra-web-tests` | Native gallery integration module tests |
| `native-web` | Pinned Web source, gallery patch, strict type check, component tests and full Web build |
| `build` | Generated assets, embedded native gallery and compiled Go binary |
| `go-test` | Thumbnail and Graph/WebDAV service tests |
| `final` | Deployable OpenCloud Extra image |

```sh
docker build -f Dockerfile.extra --target runtime -t opencloud-extra:runtime .
docker run --rm --network none \
  --entrypoint /usr/local/bin/opencloud-extra-smoke \
  opencloud-extra:runtime --runtime-only
docker run --rm --network none -v "$PWD:/src:ro" \
  -e OPENCLOUD_EXTRA_REQUIRE_CONVERTERS=1 --entrypoint python3 \
  opencloud-extra:runtime -m unittest discover -s /src/extras/tests
docker build -f Dockerfile.extra --target go-test .
```

The [native gallery build](../web-gallery/README.md) describes source/version
guards and focused Web checks. The image retains Web's license and dependency
notices under `/usr/share/licenses/opencloud-extra/web`.

The smoke command runs real HEIC, AVIF, JPEG XL, JPEG 2000, OpenEXR, HDR, TGA,
and ICO conversions and checks the installed video decoders, libvips SVG loader,
fonts, and ImageMagick policy. The renderer integration suite exercises the other
families. The final image smoke also boots a disposable OpenCloud instance and
checks its status endpoint and web assets. Both commands run without a network
and as the image's service user.

The authenticated preview smoke also checks real 2048-pixel GLB, Blender, AI, PSD, SVG and font
previews, source metadata, repeat requests, JSON headers, and denial of anonymous
access to cached private previews and metadata:

```sh
docker run --rm --network none -v "$PWD:/src:ro" \
  --entrypoint python3 opencloud-extra:local /src/extras/container/preview-smoke.py
```

The browser suite starts a disposable, seeded server on `127.0.0.1:9200`, signs
in through OpenCloud's login page, and opens actual files. It checks extra files
inside the native gallery, its photo roll, zoom/pan/rotation/reset/fullscreen,
loading and error states, and ordinary JPEG/PDF behavior. Table/tile checks cover
native Space-key selection, opening files by clicking, gallery navigation, public
share boundaries and closing with Escape. Native Details checks source dimensions,
codecs, fonts, deferred loading and absence of original downloads for rendered
extras. Mobile checks use the host's existing Details drawer.
The server and its temporary data are removed afterward. Port 9200 must be free.

```sh
cd extras/browser
npm ci
npx playwright install --with-deps chromium
OPENCLOUD_EXTRA_TEST_IMAGE=opencloud-extra:local npm test
```

On a development Mac with Google Chrome installed, set
`OPENCLOUD_EXTRA_BROWSER_CHANNEL=chrome` to use it. CI installs the pinned
Playwright Chromium build and runs the suite against both native image builds.

## Runtime packages

Dependencies come from Alpine's main and community repositories for the same
stable distribution as upstream. In particular, codec plugins are explicit:

| Capability | Packages |
| --- | --- |
| Video and audio | `ffmpeg` with HEVC, H.264, AV1, VP8/9 and audio decoders |
| SVG rendering | `vips`, `vips-tools` |
| HEIC/AVIF codecs | `libheif-libde265`, `libheif-dav1d`; `libheif-x265`, `libheif-aom` also supply smoke fixture encoders |
| Raster images, PSD, PSB, XCF | `imagemagick` and HEIC, JPEG, JP2, JXL, OpenEXR, RAW, SVG, TIFF and WebP modules |
| PDF and Illustrator | `poppler-utils` |
| Office documents | `libreoffice-writer`, `libreoffice-calc`, `libreoffice-impress`, `libreoffice-draw` |
| Camera RAW | `libraw-tools` (`simple_dcraw`, `dcraw_emu`) |
| RAR comics | `libarchive-tools` (`bsdtar`) |
| Model previews | `blender-headless`, `py3-numpy`, `python3-zstd`, `setpriv` and `py3-libseccomp` |
| Font specimens, text and archive previews | `python3`, `py3-pillow`, `py3-fonttools`, `py3-brotli` |
| Font fallbacks | `font-dejavu`, `font-noto`, `font-liberation`, `font-carlito` |

Alpine may install additional libvips modules automatically when their matching
libraries are present. Only the SVG loader is required by the extra renderer;
OpenCloud's built-in thumbnail resizer uses pure Go.

LibreOffice and headless Blender account for much of the approximately 1.6 GiB
installed dependency footprint. The application license is installed at
`/usr/share/licenses/opencloud-extra/LICENSE`.
Review the [Alpine package index](https://pkgs.alpinelinux.org/packages?branch=v3.24)
when updating the base distribution or changing converter packages.

The image defaults to two concurrent thumbnail requests, a 1 GB source-file
limit, and a 90-second renderer deadline. ImageMagick has bounded memory, disk,
image dimensions, thread count, and execution time. Its delegates and filters
are disabled, and only the required raster coders are enabled. PDF, SVG, RAW and
Office conversion use their dedicated tools. The renderer adds process resource
limits and per-format validation; the container itself can also be deployed with
the operator's memory and CPU limits.

## Model previews

Saved Blender thumbnails are read from the initial file blocks. The GLB parser
limits the JSON chunk to 8 MiB and reads only the referenced image bytes from
the binary chunk. Stored images retain their available detail.

The static fallback runs Blender with factory settings, automatic scripts
disabled and offline mode enabled. The worker queries the host's
[Landlock ABI](https://docs.kernel.org/userspace-api/landlock.html#backward-and-forward-compatibility)
before asking `setpriv` to enforce filesystem restrictions. Blender can read
its runtime files, the input and the private work directory. Only the work
directory is writable. A seccomp filter blocks socket creation. On hosts
without Landlock's truncate right, including Linux 6.1, the filter also
blocks direct truncation and read-only opens that would truncate files.

The worker skips rendering if it cannot apply the sandbox. Saved thumbnails
still work. If a valid model fails to open, check the WebDAV log for
`could not obtain source image for thumbnail` and the renderer error.

Rendering uses two CPU threads, a 60-second subprocess deadline and the
existing 2 GiB process address-space limit. The preview scene accepts up to
10,000 visible objects and 2 million faces including instances. Both grid
and gallery results use the usual thumbnail cache.
