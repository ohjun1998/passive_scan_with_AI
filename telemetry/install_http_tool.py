"""Compile a pinned HTTP tool with timing only on its ordinary target HTTP clients."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import shutil
from tempfile import TemporaryDirectory

if __package__:
    from .go_retry import run_go
else:
    from go_retry import run_go


TOOLS = {
    "katana": ("v1.9.0", "pkg/engine/common/http.go", "common", "client",
               "\tclient.CheckRetry = retryablehttp.HostSprayRetryPolicy()",
               "f2acc96304f46824c87a8202397babb032dca5418819155a01108c771a834638"),
    "httpx": ("v1.13.0", "common/httpx/httpx.go", "httpx", "httpx.client",
              "\tif httpx.Options.Protocol == HTTP11 {\n\t\thttpx.client.HTTPClient2",
              "62c31d1f838279068b9a8b3552b7366551791ce35ec85b377a6e2038bb9aeede"),
}


def install(tool):
    version, filename, package, client, anchor, digest = TOOLS[tool]
    module = "github.com/projectdiscovery/" + tool
    with TemporaryDirectory() as directory:
        temp = Path(directory)
        # Module download verifies the pinned release against Go's checksum database.
        module_info = run_go(
            ["mod", "download", "-json", module + "@" + version], cwd=temp,
            capture_stdout=True)
        info = json.loads(module_info)
        if info.get("Version") != version or info.get("Path") != module or not info.get("Sum"):
            raise ValueError("Could not verify the selected module release")
        original = Path(info["Dir"])
        data = (original / filename).read_bytes()
        source = data.decode()
        if hashlib.sha256(data).hexdigest() != digest or source.count(anchor) != 1:
            raise ValueError("The pinned HTTP client source does not match its reviewed insertion point")
        work = temp / "source"
        shutil.copytree(original, work, copy_function=shutil.copyfile)
        target = work / filename
        target.parent.chmod(0o755)
        insertion = (f"\tif {client} != nil {{\n"
                     f"\t\tobserveHTTPClients({client}.HTTPClient, {client}.HTTPClient2)\n\t}}\n")
        target.write_text(source.replace(anchor, insertion + anchor), encoding="utf-8")
        observer = Path(__file__).with_name("http_observer.go").read_text(encoding="utf-8")
        target.with_name("request_load_observer.go").write_text(
            observer.replace("package telemetry", "package " + package, 1), encoding="utf-8")
        run_go(["install", "-mod=readonly", "./cmd/" + tool], cwd=work,
               env={**os.environ, "GOWORK": "off"})


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("tool", choices=TOOLS)
    install(parser.parse_args().tool)
