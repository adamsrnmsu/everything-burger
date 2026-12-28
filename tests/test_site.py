import dataclasses
import os
import re
import subprocess
from pathlib import Path

import pytest

from burger import bennu
from burger.config import BurgerError, Settings
from burger.site import build_dockerfile, load_site, patch_dockerfile, redact, site_image
from tests.fakes import FakeHost, StrictHost, watch_loud

PEM = "-----BEGIN CERTIFICATE-----\nMIIB\n-----END CERTIFICATE-----\n"


def write_site(tmp_path, text):
    path = tmp_path / "site.yaml"
    path.write_text(text)
    return {"BURGER_SITE_CONFIG": str(path)}


def ca(tmp_path, name="ca.pem", body=PEM):
    path = tmp_path / name
    path.write_text(body)
    return path


FULL = """
proxy: {{http: "http://p:8080", https: "http://p:8080", no_proxy: "localhost,.site"}}
ca_certs: [{ca}]
mirrors:
  registry: reg.site/
  pypi: https://pypi.site/simple
  apt: https://apt.site/ubuntu
  go: https://go.site
  git: {{"https://github.com/": "https://gitlab.site/gh/"}}
  urls: {{"https://github.com/": "https://m.site/gh/"}}
dockerfile_extra: RUN true
"""


def test_no_site_file(tmp_path):
    assert load_site(env={}, home=tmp_path) is None


def test_env_var_path_must_exist(tmp_path):
    with pytest.raises(BurgerError, match="BURGER_SITE_CONFIG"):
        load_site(env={"BURGER_SITE_CONFIG": str(tmp_path / "nope.yaml")}, home=tmp_path)


def test_default_path(tmp_path):
    cfg = tmp_path / ".config" / "burger" / "site.yaml"
    cfg.parent.mkdir(parents=True)
    cfg.write_text("proxy: {https: http://p:8080}\n")
    site = load_site(env={}, home=tmp_path)
    assert site.proxy == {"https": "http://p:8080"}
    assert site.path == cfg


def test_unknown_fields_rejected(tmp_path):
    with pytest.raises(BurgerError, match="'mirror'"):
        load_site(env=write_site(tmp_path, "mirror: {}\n"), home=tmp_path)
    with pytest.raises(BurgerError, match="'pypy'"):
        load_site(env=write_site(tmp_path, "mirrors: {pypy: x}\n"), home=tmp_path)
    with pytest.raises(BurgerError, match="'htps'"):
        load_site(env=write_site(tmp_path, "proxy: {htps: x}\n"), home=tmp_path)


def test_ca_missing_or_not_pem(tmp_path):
    good = ca(tmp_path)
    with pytest.raises(BurgerError, match=r"ca_certs\[0\].*missing\.pem"):
        load_site(env=write_site(tmp_path, f"ca_certs: [{tmp_path}/missing.pem]\n"), home=tmp_path)
    bad = ca(tmp_path, "bad.pem", "not a cert\n")
    with pytest.raises(BurgerError, match=r"ca_certs\[1\].*bad\.pem"):
        load_site(env=write_site(tmp_path, f"ca_certs: [{good}, {bad}]\n"), home=tmp_path)


def test_bundle_concatenates(tmp_path):
    a = ca(tmp_path, "a.pem", PEM.replace("MIIB", "AAAA"))
    b = ca(tmp_path, "b.pem", PEM.replace("MIIB", "BBBB"))
    site = load_site(env=write_site(tmp_path, f"ca_certs: [{a}, {b}]\n"), home=tmp_path)
    bundle = site.bundle(tmp_path / "work")
    assert bundle == tmp_path / "work" / "site" / "ca-bundle.pem"
    text = bundle.read_text()
    assert text.count("BEGIN CERTIFICATE") == 2 and "AAAA" in text and "BBBB" in text
    nosite = load_site(env=write_site(tmp_path, "proxy: {http: x}\n"), home=tmp_path)
    assert nosite.bundle(tmp_path / "work") is None


def test_env_values(tmp_path):
    site = load_site(env=write_site(tmp_path, FULL.format(ca=ca(tmp_path))), home=tmp_path)
    env = site.env("/ca.crt")
    for name in ("HTTP_PROXY", "HTTPS_PROXY"):
        assert env[name] == env[name.lower()] == "http://p:8080"
    assert env["NO_PROXY"] == env["no_proxy"] == "localhost,.site"
    for name in ("SSL_CERT_FILE", "REQUESTS_CA_BUNDLE", "PIP_CERT", "CURL_CA_BUNDLE",
                 "GIT_SSL_CAINFO", "NODE_EXTRA_CA_CERTS"):  # fmt: skip
        assert env[name] == "/ca.crt"
    assert env["UV_NATIVE_TLS"] == "1"
    assert env["PIP_INDEX_URL"] == env["UV_INDEX_URL"] == env["UV_DEFAULT_INDEX"]
    assert env["PIP_INDEX_URL"] == "https://pypi.site/simple"
    assert env["GOPROXY"] == "https://go.site"
    assert "GOSUMDB" not in env
    off = load_site(env=write_site(tmp_path, 'mirrors: {gosumdb: "off"}\n'), home=tmp_path)
    assert off.env("/ca.crt") == {"GOSUMDB": "off"}


def test_redact():
    assert redact("https://u:p@h/x and http://h2/") == "https://***@h/x and http://h2/"


FIXTURE = Path(__file__).parent / "fixtures" / "bennu-test.Dockerfile"


def full_site(tmp_path, extra=""):
    return load_site(env=write_site(tmp_path, FULL.format(ca=ca(tmp_path)) + extra), home=tmp_path)


def test_layer_order_and_values(tmp_path):
    lines = full_site(tmp_path).layer().splitlines()
    first = {key: next(i for i, ln in enumerate(lines) if ln.startswith(key))
             for key in ("COPY burger-site.crt", "ENV ", "RUN ")}  # fmt: skip
    assert first["COPY burger-site.crt"] < first["ENV "] < first["RUN "]
    text = "\n".join(lines)
    assert 'Acquire::https::CAInfo "/usr/local/share/ca-certificates/burger-site.crt";' in text
    assert 'HTTPS_PROXY="http://p:8080"' in text
    assert "apt.site/ubuntu" in text
    assert lines[-1] == "RUN true"  # dockerfile_extra last
    proxy_only = load_site(
        env=write_site(tmp_path, "proxy: {https: http://p:8080}\n"), home=tmp_path
    )
    assert "COPY" not in proxy_only.layer() and "SSL_CERT_FILE" not in proxy_only.layer()


def test_patch_bennu_fixture(tmp_path):
    site = full_site(tmp_path)
    original = FIXTURE.read_text()
    patched = patch_dockerfile(original, site)
    plines = patched.splitlines()
    assert plines[1] == "FROM reg.site/ubuntu:22.04"  # after the leading comment
    assert plines[2 : 2 + len(site.layer().splitlines())] == site.layer().splitlines()
    runs = [ln for ln in original.splitlines() if ln.startswith("RUN ")]
    tail = plines[2 + len(site.layer().splitlines()) :]
    assert [ln for ln in tail if ln.startswith("RUN ")] == [
        r.replace("https://github.com/", "https://m.site/gh/") for r in runs
    ]
    assert "https://m.site/gh/zeromq/libzmq/releases" in patched
    assert "https://raw.githubusercontent.com/golangci" in patched  # not under github.com/


def test_patch_multistage_and_flags(tmp_path):
    site = full_site(tmp_path)
    text = "FROM --platform=linux/amd64 golang:1.24 AS build\nRUN make\nFROM build\nFROM scratch\n"
    out = patch_dockerfile(text, site).splitlines()
    layer = site.layer().splitlines()
    assert out[0] == "FROM --platform=linux/amd64 reg.site/golang:1.24 AS build"
    assert out[1 : 1 + len(layer)] == layer
    assert out[1 + len(layer) :] == ["RUN make", "FROM build", "FROM scratch"]


def test_tag_changes_with_site_and_ca(tmp_path):
    cert = ca(tmp_path)
    env = write_site(tmp_path, f"ca_certs: [{cert}]\n")
    t1 = load_site(env=env, home=tmp_path).tag()
    assert len(t1) == 12 and int(t1, 16) >= 0
    cert.write_text(PEM.replace("MIIB", "ZZZZ"))
    t2 = load_site(env=env, home=tmp_path).tag()
    write_site(tmp_path, f"ca_certs: [{cert}]\nproxy: {{http: x}}\n")
    t3 = load_site(env=env, home=tmp_path).tag()
    assert len({t1, t2, t3}) == 3


def test_image_name(tmp_path):
    assert full_site(tmp_path).image_name("ubuntu:22.04") == "reg.site/ubuntu:22.04"
    plain = load_site(env=write_site(tmp_path, "proxy: {http: x}\n"), home=tmp_path)
    assert plain.image_name("ubuntu:22.04") == "ubuntu:22.04"


# ---------------------------------------------------------------- docker steps (Task 3)


def _host(tmp_path, site=None, responses=None, cls=FakeHost):
    settings = Settings.from_env(tmp_path)
    settings = dataclasses.replace(settings, work=tmp_path / "work")
    return cls(responses or {}, settings, site=site)


def _made(cmd):
    """The folder a container run mounts as /out."""
    return next(Path(a[: -len(":/out")]) for a in cmd if a.endswith(":/out"))


def _builds(host, make):
    """Run `make(folder, script)` for each container that can write /out, as its command."""
    real = host.run

    def run(cmd, **kw):
        cmd = [str(c) for c in cmd]
        res = real(cmd, **kw)
        if cmd[:2] == ["docker", "run"] and any(a.endswith(":/out") for a in cmd):
            make(_made(cmd), cmd[-1])
        return res

    host.run = run
    return host


def _wheel(out, script):
    if "uv build" in script:
        (out / "pybennu-6.0.0-py3-none-any.whl").write_text("")


def test_no_site_commands_unchanged(tmp_path, monkeypatch):
    """Without a site file, build_bennu and bennu_check issue exactly today's commands."""
    monkeypatch.delenv("BURGER_BENNU_REPO", raising=False)
    out = tmp_path / "out"
    out.mkdir()
    version = subprocess.CompletedProcess([], 0, "6.0.1\n", "")
    host = _builds(_host(tmp_path, responses={"docker run --rm -v": version}), _wheel)
    wt = tmp_path / "wt"
    bennu.build_bennu(host, wt, out, {"bennu": {}}, ["deb", "pybennu"], ["loguru>=0.7,<1"])
    bennu.bennu_check(host, wt)
    T, R, W = str(tmp_path), str(tmp_path.resolve()), str((tmp_path / "work").resolve())
    uid = f"{os.getuid()}:{os.getgid()}"
    img = host.calls[0][host.calls[0].index("-t") + 1]
    assert re.fullmatch(rf"burger-bennu-build:22\.04-{tmp_path.name}-[0-9a-f]{{8}}", img)
    B = str(_made(host.calls[1]))
    assert Path(B).parent == tmp_path and not Path(B).exists()  # beside out/, gone afterwards
    assert host.calls == [
        ["docker", "build", "--label", "burger.built=1", "-t", img, f"{T}/wt/docker/test"],
        ["docker", "run", "--rm", "-v", f"{R}/wt:{R}/wt:ro", "-v", f"{B}:/out", img,
         "bash", "-ec",
         f"cp -r {R}/wt/src/pybennu /tmp/pyb && pip3 install -q uv && uv build -q --wheel "
         f"-o /tmp/w /tmp/pyb && cp /tmp/w/pybennu-*.whl /out/ && chown {uid} /out/pybennu-*.whl"],
        ["docker", "run", "--rm", "-v", f"{B}:/out", img, "bash", "-ec",
         f"pip3 wheel -q --no-deps -w /out/wheels 'loguru>=0.7,<1' && chown -R {uid} /out/wheels"],
        ["docker", "run", "--rm", "-v", f"{W}/repos/bennu:{W}/repos/bennu:ro",
         "-v", f"{R}/wt:{R}/wt:ro", "-v", f"{B}:/out", img, "bash", "-ec",
         "git config --global --add safe.directory '*' && mkdir -p /tmp/b && cd /tmp/b && "
         f"cmake -DBUILD_TESTS=OFF {R}/wt >/dev/null && "
         f'make -j"$(nproc)" package >/dev/null && cp bennu-*.deb /out/bennu.deb && '
         f"chown {uid} /out/bennu.deb"],
        ["docker", "run", "--rm", "-v", f"{B}:/out:ro", img, "dpkg-deb", "-f",
         "/out/bennu.deb", "Version"],
        ["bash", f"{T}/wt/docker/test/run.sh", "-s", T + "/wt", "build", "smoke", "ctest",
         "pytest", "gotest"],
    ]  # fmt: skip
    nosite = _host(tmp_path)
    assert site_image(nosite, "golang:1.24") == "golang:1.24" and nosite.calls == []


def _cpack_made(out, arch, name="bennu-6.0.1-g1_arm64.deb"):
    """What the arm64 build script leaves in out/ for burger to read back."""
    out.mkdir(parents=True, exist_ok=True)
    (out / "deb-name").write_text(name + "\n")
    (out / "deb-arch").write_text(arch + "\n")


def test_build_bennu_arm64_builds_natively_and_relabels_only_when_needed(tmp_path, monkeypatch):
    monkeypatch.delenv("BURGER_BENNU_REPO", raising=False)
    version = subprocess.CompletedProcess([], 0, "6.0.1\n", "")
    out = tmp_path / "out"
    out.mkdir()
    host = _host(tmp_path, responses={"docker run": version})
    _builds(host, lambda o, _: _cpack_made(o, "amd64", "bennu-6.0.1-g1_amd64.deb"))  # before #78
    man = {"bennu": {}}
    bennu.build_bennu(host, tmp_path / "wt", out, man, ["deb"], [], arm64=True)
    assert man["bennu"]["relabel_needed"] is True and man["bennu"]["deb_arch"] == "amd64"
    assert man["bennu"]["deb_file"].endswith("_amd64.deb")
    build, make, ver = host.calls
    assert build[:4] == ["docker", "build", "--platform", "linux/arm64"]
    assert build[build.index("-t") + 1].startswith("burger-bennu-build:22.04-arm64-")
    for run in (make, ver):  # every container, the version probe too, is arm64
        assert run[:4] == ["docker", "run", "--platform", "linux/arm64"]
    script = make[-1]
    assert "dpkg --print-architecture" in script and "dpkg-deb -R /out/bennu.deb" in script
    # Architecture is rewritten only when cpack's differs, after recording it; Depends always goes
    assert script.index("dpkg-deb --field /out/bennu.deb Architecture") < script.index("if [ ")
    assert script.index("if [ ") < script.index("; fi") < script.index("dpkg-deb -R")
    assert 'fix="/^Depends:/d"' in script and "s/^Architecture:.*/Architecture: $arch/" in script
    assert script.endswith(f"chown {os.getuid()}:{os.getgid()} /out/bennu.deb")
    # a head with #78: cpack already wrote arm64, the manifest says no relabel was needed
    native = {"bennu": {}}
    host = _host(tmp_path, responses={"docker run": version})
    _builds(host, lambda o, _: _cpack_made(o, "arm64"))
    bennu.build_bennu(host, tmp_path / "wt", out, native, ["deb"], [], arm64=True)
    assert native["bennu"] | {"deb_version": "x"} == {
        "deb_file": "bennu-6.0.1-g1_arm64.deb",
        "deb_arch": "arm64",
        "relabel_needed": False,
        "deb_version": "x",
    } | {"deb_version": "x"}
    # the amd64 path keeps today's commands: no platform, no relabel (test above)
    amd = _host(tmp_path, responses={"docker run": version})
    man = {"bennu": {}}
    bennu.build_bennu(amd, tmp_path / "wt", out, man, ["deb"], [])
    assert not any("--platform" in c for c in amd.calls)
    assert "dpkg-deb -R" not in amd.calls[1][-1] and "relabel_needed" not in man["bennu"]


@pytest.mark.parametrize("stale", [False, True])
def test_build_bennu_extra_wheels_start_from_an_empty_dir(tmp_path, monkeypatch, stale):
    monkeypatch.delenv("BURGER_BENNU_REPO", raising=False)
    out = tmp_path / "out"
    out.mkdir()
    if stale:
        (out / "pybennu-5.0.0-py3-none-any.whl").write_text("")
        (out / "wheels").mkdir()
        (out / "wheels" / "old-1-py3-none-any.whl").write_text("")

    def make(o, script):
        _wheel(o, script)
        if "pip3 wheel" in script:
            (o / "wheels").mkdir()
            (o / "wheels" / "loguru-0.7-py3-none-any.whl").write_text("")

    man = {"bennu": {}}
    host = _builds(_host(tmp_path), make)
    bennu.build_bennu(host, tmp_path / "wt", out, man, ["pybennu"], ["loguru"])
    assert man["bennu"]["wheel"] == "pybennu-6.0.0-py3-none-any.whl"
    assert man["bennu"]["wheels"] == ["loguru-0.7-py3-none-any.whl"]
    assert [p.name for p in (out / "wheels").iterdir()] == man["bennu"]["wheels"]


def test_site_image_reuse_and_rebuild(tmp_path):
    site = full_site(tmp_path)
    tag = f"burger-site/golang_1.24:{site.tag()}"
    present = _host(
        tmp_path, site, {f"docker image inspect {tag}": subprocess.CompletedProcess([], 0)}
    )
    assert site_image(present, "golang:1.24") == tag
    assert not [c for c in present.calls if c[:2] == ["docker", "build"]]
    # StrictHost: a missing image is inspect's exit 1, which must not raise
    missing = _host(
        tmp_path, site, {"docker image inspect": subprocess.CompletedProcess([], 1)}, StrictHost
    )
    assert site_image(missing, "golang:1.24") == tag
    builds = [c for c in missing.calls if c[:2] == ["docker", "build"]]
    assert len(builds) == 1 and builds[0][builds[0].index("-t") + 1] == tag
    ctx = Path(builds[0][-1])
    assert ctx.name == f"golang_1.24-{site.tag()}" and ctx.parent.name == "build"
    assert ctx.joinpath("Dockerfile").read_text().splitlines()[0] == "FROM reg.site/golang:1.24"
    assert ctx.joinpath("burger-site.crt").read_text().startswith("-----BEGIN CERTIFICATE-----")
    changed = load_site(
        env=write_site(tmp_path, FULL.format(ca=ca(tmp_path)).replace("pypi.site", "pypi2.site")),
        home=tmp_path,
    )
    assert changed.tag() != site.tag()


def test_build_dockerfile_with_site(tmp_path):
    site = full_site(tmp_path)
    context = tmp_path / "bennu" / "docker" / "test"
    context.mkdir(parents=True)
    context.joinpath("Dockerfile").write_text(FIXTURE.read_text())
    context.joinpath("run.sh").write_text("#!/bin/sh\n")
    before = {p.name: p.read_bytes() for p in context.iterdir()}
    host = _host(tmp_path, site)
    build_dockerfile(host, context, "burger-bennu-build:22.04")
    (cmd,) = host.calls
    assert cmd[:2] == ["docker", "build"]
    assert "HTTPS_PROXY=http://p:8080" in cmd and "https_proxy=http://p:8080" in cmd
    assert cmd[cmd.index("-t") + 1] == "burger-bennu-build:22.04"
    ctx = Path(cmd[-1])
    assert ctx != context
    assert ctx.joinpath("Dockerfile").read_text().splitlines()[1] == "FROM reg.site/ubuntu:22.04"
    assert ctx.joinpath("burger-site.crt").is_file() and ctx.joinpath("run.sh").is_file()
    assert {p.name: p.read_bytes() for p in context.iterdir()} == before
    nosite = _host(tmp_path)
    build_dockerfile(nosite, context, "x:1")
    assert nosite.calls == [
        ["docker", "build", "--label", "burger.built=1", "-t", "x:1", str(context)]
    ]


def test_bennu_check_prebuilds_verify_image_with_site(tmp_path):
    host = _host(tmp_path, full_site(tmp_path))
    wt = tmp_path / "wt"
    (wt / "docker" / "test").mkdir(parents=True)
    (wt / "docker" / "test" / "Dockerfile").write_text("FROM ubuntu:22.04\n")
    bennu.bennu_check(host, wt)
    assert host.calls[0][:2] == ["docker", "build"]
    assert host.calls[0][host.calls[0].index("-t") + 1] == "bennu-verify:22.04-lint"
    assert host.calls[-1][:2] == ["bash", str(wt / "docker" / "test" / "run.sh")]


def test_probe_answers_errors_and_5xx(tmp_path):
    import http.server
    import threading

    from burger.site import probe

    class H(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(503 if self.path == "/down" else 404)
            self.end_headers()

        def log_message(self, *_a):
            pass

    srv = http.server.HTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        site = load_site(env=write_site(tmp_path, "mirrors: {}\n"), home=tmp_path)
        base = f"http://127.0.0.1:{srv.server_port}"
        assert probe(f"{base}/simple", site, None) is None  # 404 still answers
        assert probe(f"{base}/down", site, None) == "HTTP 503"
    finally:
        srv.shutdown()
    assert probe(f"http://127.0.0.1:{srv.server_port}/", site, None, timeout=2)


# ---------------------------------------------------------------- final review fixes


def test_tag_follows_expanded_values(tmp_path):
    cfg = write_site(tmp_path, "mirrors: {go: '${GOMIRROR}'}\n")
    a = load_site(env={**cfg, "GOMIRROR": "https://go1"}, home=tmp_path).tag()
    b = load_site(env={**cfg, "GOMIRROR": "https://go2"}, home=tmp_path).tag()
    assert a != b


def test_bundle_is_world_readable(tmp_path):
    import stat

    old = os.umask(0o077)
    try:
        site = load_site(env=write_site(tmp_path, f"ca_certs: [{ca(tmp_path)}]\n"), home=tmp_path)
        mode = stat.S_IMODE(site.bundle(tmp_path / "work").stat().st_mode)
    finally:
        os.umask(old)
    assert mode == 0o644


def test_registry_gets_trailing_slash(tmp_path):
    site = load_site(
        env=write_site(tmp_path, "mirrors: {registry: reg.site/docker}\n"), home=tmp_path
    )
    assert site.image_name("ubuntu:22.04") == "reg.site/docker/ubuntu:22.04"


def test_probe_honors_site_no_proxy(tmp_path, monkeypatch):
    import burger.site as site_mod

    seen = {}

    class Opener:
        def open(self, url, timeout):
            raise OSError("unreached")

    def build_opener(*handlers):
        seen["proxies"] = next(h.proxies for h in handlers if hasattr(h, "proxies"))
        return Opener()

    monkeypatch.setattr(site_mod.urllib.request, "build_opener", build_opener)
    cfg = "proxy: {https: 'http://p:8080', no_proxy: '.site.internal'}\n"
    site = load_site(env=write_site(tmp_path, cfg), home=tmp_path)
    site_mod.probe("https://pypi.site.internal/simple", site, None)
    assert seen["proxies"] == {}
    site_mod.probe("https://pypi.example.com/simple", site, None)
    assert seen["proxies"] == {"https": "http://p:8080"}


def test_stage_names_are_case_insensitive(tmp_path):
    site = full_site(tmp_path)
    out = patch_dockerfile("FROM ubuntu:22.04 AS Builder\nFROM builder\n", site).splitlines()
    assert out.count("FROM builder") == 1
    assert sum(ln.startswith("COPY burger-site.crt") for ln in out) == 1


def test_suite_never_reads_the_hosts_site_file():
    assert "BURGER_SITE_CONFIG" not in os.environ
    assert load_site() is None  # HOME points at an empty temp dir, not the real one


def test_bennu_startup_removes_the_usr_local_build_before_dpkg():
    lines = bennu.bennu_startup({"bennu": {"deb_version": "6.0.1"}}).splitlines()
    rm = next(i for i, ln in enumerate(lines) if ln.startswith("rm -f /usr/local/bin/bennu-"))
    assert rm < next(i for i, ln in enumerate(lines) if ln.startswith("dpkg -i"))


def test_bennu_startup_removes_usr_local_copies_of_the_debs_libraries():
    lines = bennu.bennu_startup({"bennu": {"deb_version": "6.0.1"}}).splitlines()
    dpkg = next(i for i, ln in enumerate(lines) if ln.startswith("dpkg -i"))
    assert "dpkg -L bennu" in lines[dpkg + 1] and "/usr/local/lib/" in lines[dpkg + 1]


def test_build_dockerfile_with_site_patches_the_named_dockerfile(tmp_path):
    context = tmp_path / "minimega"
    (context / "docker").mkdir(parents=True)
    (context / "docker" / "Dockerfile").write_text("FROM ubuntu:22.04\nRUN true\n")
    host = _host(tmp_path, full_site(tmp_path))
    build_dockerfile(host, context, "burger/minimega:abc", dockerfile="docker/Dockerfile")
    (cmd,) = host.calls
    ctx = Path(cmd[-1])
    assert ctx != context and cmd[cmd.index("-f") + 1] == str(ctx / "docker" / "Dockerfile")
    assert "FROM reg.site/ubuntu:22.04" in (ctx / "docker" / "Dockerfile").read_text()
    assert (context / "docker" / "Dockerfile").read_text() == "FROM ubuntu:22.04\nRUN true\n"


def test_ca_certs_must_be_a_list(tmp_path):
    with pytest.raises(BurgerError, match="ca_certs must be a list"):
        load_site(env=write_site(tmp_path, f"ca_certs: {ca(tmp_path)}\n"), home=tmp_path)


def test_layer_escapes_percent_dollar_and_sed_specials(tmp_path):
    text = "proxy: {https: 'http://u%40x:pa$s@p:8080'}\nmirrors: {apt: 'http://m/a&b#c'}\n"
    layer = load_site(env=write_site(tmp_path, text), home=tmp_path).layer()
    assert "u%%40x" in layer and "pa$s" in layer  # printf format, single-quoted
    assert 'HTTPS_PROXY="http://u%40x:pa\\$s@p:8080"' in layer
    assert "'s#http://archive.ubuntu.com/ubuntu#http://m/a\\&b\\#c#g'" in layer
    assert "http://ports.ubuntu.com/ubuntu-ports" in layer


def test_scalar_mirrors_are_strings(tmp_path):
    site = load_site(env=write_site(tmp_path, "mirrors: {registry: 5, go: 7}\n"), home=tmp_path)
    assert site.mirrors == {"registry": "5/", "go": "7"}


def test_bundle_not_rewritten_when_unchanged(tmp_path):
    site = load_site(env=write_site(tmp_path, f"ca_certs: [{ca(tmp_path)}]\n"), home=tmp_path)
    bundle = site.bundle(tmp_path / "work")
    os.utime(bundle, (1, 1))
    site.bundle(tmp_path / "work")
    assert bundle.stat().st_mtime == 1


def test_probe_strict_fails_404(tmp_path):
    import http.server
    import threading

    from burger.site import probe

    class H(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(404)
            self.end_headers()

        def log_message(self, *_a):
            pass

    srv = http.server.HTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        site = load_site(env=write_site(tmp_path, "mirrors: {}\n"), home=tmp_path)
        assert probe(f"http://127.0.0.1:{srv.server_port}/x", site, None, strict=True) == "HTTP 404"
    finally:
        srv.shutdown()


@pytest.mark.parametrize(
    "body, msg",
    [
        ("proxy: [x]\n", "proxy must be a mapping"),
        ("mirrors: [x]\n", "mirrors must be a mapping"),
        ("mirrors: {git: [x]}\n", "mirrors.git must map origin URLs"),
        ("mirrors: {urls: x}\n", "mirrors.urls must map origin URLs"),
        ("proxy: {http: '${NOPE_SITE_VAR}'}\n", "unset environment variables: NOPE_SITE_VAR"),
    ],
)
def test_bad_site_fields_are_burger_errors(tmp_path, monkeypatch, body, msg):
    monkeypatch.delenv("NOPE_SITE_VAR", raising=False)
    with pytest.raises(BurgerError, match=msg) as e:
        load_site(env=write_site(tmp_path, body), home=tmp_path)
    assert "site.yaml" in str(e.value)


@pytest.mark.parametrize(
    "code, strict, answer",
    [
        (399, True, None),
        (400, False, None),
        (400, True, "HTTP 400"),
        (499, False, None),
        (500, False, "HTTP 500"),
        (500, True, "HTTP 500"),
    ],
)
def test_probe_status_boundaries(tmp_path, code, strict, answer):
    import http.server
    import threading

    from burger.site import probe

    class H(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(code)
            self.send_header("Content-Length", "0")
            self.end_headers()

        def log_message(self, *_a):
            pass

    srv = http.server.HTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        site = load_site(env=write_site(tmp_path, "mirrors: {}\n"), home=tmp_path)
        assert probe(f"http://127.0.0.1:{srv.server_port}/", site, None, strict=strict) == answer
    finally:
        srv.shutdown()


def test_site_image_asks_docker_for_the_tag_quietly(tmp_path):
    site = full_site(tmp_path)
    host = _host(
        tmp_path, site, {"docker image inspect": subprocess.CompletedProcess([], 1)}, StrictHost
    )
    loud = watch_loud(host)
    site_image(host, "golang:1.24")
    assert not [c for c in loud if "image inspect" in c]


def test_build_bennu_reads_the_deb_version_from_the_captured_output(tmp_path, monkeypatch):
    monkeypatch.delenv("BURGER_BENNU_REPO", raising=False)
    version = subprocess.CompletedProcess([], 0, "6.0.1\n", "")
    host = _host(tmp_path, responses={"docker run": version}, cls=StrictHost)
    man = {"bennu": {}}
    bennu.build_bennu(host, tmp_path / "wt", tmp_path / "out", man, ["deb"], [])
    assert man["bennu"]["deb_version"] == "6.0.1"


def _deb_host(tmp_path, dirty="", arch="arm64"):
    """A host whose container run leaves a deb that names its own build in /out."""
    (tmp_path / "out").mkdir(exist_ok=True)
    host = _host(tmp_path, responses={
        f"git -C {tmp_path / 'wt'} status": subprocess.CompletedProcess([], 0, dirty, ""),
    })  # fmt: skip
    host.compiles = 0

    def make(o, script):
        if "cmake" in script:
            host.compiles += 1
            _cpack_made(o, arch)
            (o / "bennu.deb").write_text(f"build {host.compiles}")

    return _builds(host, make)


def _wipe(out):
    """What a sync does to the last build."""
    for f in out.iterdir():
        f.unlink()


@pytest.mark.parametrize("arm64", [False, True])
def test_bennu_deb_of_a_commit_is_compiled_once(tmp_path, monkeypatch, arm64):
    monkeypatch.delenv("BURGER_BENNU_REPO", raising=False)
    host, out = _deb_host(tmp_path), tmp_path / "out"

    def build(sha, **kw):
        man = {"bennu": {"sha": sha}}
        bennu.build_bennu(host, tmp_path / "wt", out, man, ["deb"], [], **{"arm64": arm64} | kw)
        return man["bennu"]

    first = build("a" * 40)
    _wipe(out)
    assert build("a" * 40) == first  # the manifest facts come from the cached files too
    assert host.compiles == 1 and (out / "bennu.deb").read_text() == "build 1"
    build("b" * 40)
    assert host.compiles == 2 and (out / "bennu.deb").read_text() == "build 2"
    build("a" * 40, arm64=not arm64)  # the other architecture is another deb
    assert host.compiles == 3
    monkeypatch.setattr(bennu, "_RELABEL", " && true")  # and so is another repack
    build("a" * 40)
    assert host.compiles == 4
    assert not [p for p in (host.s.work / "cache").iterdir() if not p.name.startswith("bennu-")]


def test_bennu_deb_of_an_edited_tree_is_not_cached(tmp_path, monkeypatch):
    monkeypatch.delenv("BURGER_BENNU_REPO", raising=False)
    host = _deb_host(tmp_path, dirty=" M CMakeLists.txt\n")
    for _ in range(2):
        man = {"bennu": {"sha": "a" * 40}}
        bennu.build_bennu(host, tmp_path / "wt", tmp_path / "out", man, ["deb"], [])
    assert host.compiles == 2 and not (host.s.work / "cache").exists()


def test_two_boards_that_cache_one_commit_keep_one_deb(tmp_path):
    out, cached = tmp_path / "out", tmp_path / "cache" / "bennu-x"
    out.mkdir()
    for text in ("one", "two"):
        (out / "bennu.deb").write_text(text)
        bennu._cache_deb(cached, out, ["bennu.deb"])
    assert (cached / "bennu.deb").read_text() == "one"
    assert [p.name for p in cached.parent.iterdir()] == ["bennu-x"]


def test_a_link_from_the_bennu_build_reaches_neither_out_nor_the_cache(tmp_path, monkeypatch):
    monkeypatch.delenv("BURGER_BENNU_REPO", raising=False)
    out, victim = tmp_path / "out", tmp_path / "victim"
    victim.write_text("mine")

    def plant(o, script):
        if "cmake" in script:
            (o / "bennu.deb").unlink()
            (o / "bennu.deb").symlink_to(victim)
            (o / "00-burger-bennu.sh").symlink_to(victim)  # burger writes this one itself, later

    host = _builds(_deb_host(tmp_path), plant)
    with pytest.raises(BurgerError, match=r"a link, not a file: .*bennu\.deb"):
        bennu.build_bennu(host, tmp_path / "wt", out, {"bennu": {"sha": "a" * 40}}, ["deb"], [])
    assert list(out.iterdir()) == [] and not (host.s.work / "cache").exists()
    assert not list(tmp_path.glob("bennu-build-*")) and victim.read_text() == "mine"


def test_a_failed_bennu_build_leaves_nothing_in_out(tmp_path, monkeypatch):
    monkeypatch.delenv("BURGER_BENNU_REPO", raising=False)
    out = tmp_path / "out"

    def fail(o, script):
        if "cmake" in script:
            (o / "00-burger-bennu.sh").symlink_to("/etc/passwd")
            raise BurgerError("command failed (2)")

    host = _builds(_deb_host(tmp_path), fail)
    with pytest.raises(BurgerError, match="command failed"):
        bennu.build_bennu(host, tmp_path / "wt", out, {"bennu": {}}, ["deb"], [])
    assert list(out.iterdir()) == [] and not list(tmp_path.glob("bennu-build-*"))


def test_a_cached_deb_is_not_written_through_a_link(tmp_path, monkeypatch):
    monkeypatch.delenv("BURGER_BENNU_REPO", raising=False)
    host, out, victim = _deb_host(tmp_path), tmp_path / "out", tmp_path / "victim"
    victim.write_text("mine")
    for _ in range(2):
        bennu.build_bennu(host, tmp_path / "wt", out, {"bennu": {"sha": "a" * 40}}, ["deb"], [])
        (out / "bennu.deb").unlink()
        (out / "bennu.deb").symlink_to(victim)
    bennu.build_bennu(host, tmp_path / "wt", out, {"bennu": {"sha": "a" * 40}}, ["deb"], [])
    assert host.compiles == 1 and victim.read_text() == "mine"
    assert (out / "bennu.deb").read_text() == "build 1"


def test_each_checkout_and_board_has_its_own_bennu_build_image(tmp_path, monkeypatch):
    monkeypatch.delenv("BURGER_BENNU_REPO", raising=False)
    tags = []
    for board in ("one/robust", "one/arm64", "two/robust", "two/robust"):
        out = tmp_path / board / "out"
        out.mkdir(parents=True, exist_ok=True)
        host = _host(tmp_path)
        bennu.build_bennu(host, tmp_path / "wt", out, {"bennu": {}}, ["deb"], [])
        build, *runs = host.calls
        tags.append(build[build.index("-t") + 1])
        assert runs and all(tags[-1] in c for c in runs)
    assert len(set(tags)) == 3 and tags[2] == tags[3]


def test_a_link_anywhere_in_the_build_output_is_refused(tmp_path):
    (tmp_path / "wheels").mkdir()
    (tmp_path / "wheels" / "x.whl").symlink_to("/etc/passwd")
    with pytest.raises(BurgerError, match=r"wheels/x\.whl"):
        bennu._refuse_links(tmp_path)
