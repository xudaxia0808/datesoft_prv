"""Publish the checked-in Windows package from a private GitHub Actions run."""
import hashlib
import json
import os
from pathlib import Path
import re
import sys
from urllib.request import Request, urlopen


def require(condition, message):
    if not condition:
        raise RuntimeError(message)


def prepare(tag):
    require(re.fullmatch(r'v\d+\.\d+\.\d+', tag), "Invalid release tag")
    source = Path("common.py").read_text(encoding="utf-8")
    require(f'VERSION = "{tag[1:]}"' in source.splitlines(), "Version mismatch")
    setup = Path("downloads/DataCabinet-Setup-x64.exe")
    checksum = setup.with_suffix(".exe.sha256")
    parts = checksum.read_text("ascii").split()
    digest = hashlib.sha256(setup.read_bytes()).hexdigest()
    require(len(parts) == 2 and parts[0].lower() == digest and parts[1] == setup.name,
            "Installer hash or filename mismatch")
    notes = Path(f"releases/{tag}.md").read_text("utf-8")
    require(digest in notes.lower(), "Update the checksum in the release notes")
    return notes, [setup, checksum]


def request(endpoint, data=None, method=None, upload=False):
    domain = "uploads.github.com" if upload else "api.github.com"
    headers = {"Accept": "application/vnd.github+json",
               "Authorization": "Bearer " + os.environ["GH_TOKEN"]}
    if upload:
        headers["Content-Type"] = "application/octet-stream"
    elif data is not None:
        data = json.dumps(data).encode()
        headers["Content-Type"] = "application/json"
    req = Request(f"https://{domain}/repos/{os.environ['GITHUB_REPOSITORY']}{endpoint}",
                  headers=headers, data=data, method=method)
    with urlopen(req, timeout=120) as response:
        return json.load(response)


def publish(tag):
    notes, files = prepare(tag)
    sha = os.environ["GITHUB_SHA"]
    require(request("")["private"], "Repository must be private")
    releases = [r for r in request("/releases?per_page=100") if r["tag_name"] == tag]
    if releases:
        release = releases[0]
        require(release["draft"] and release["target_commitish"] == sha,
                "Refusing to overwrite an existing version")
    else:
        release = request("/releases", {"tag_name": tag, "name": f"数据柜 {tag}",
                          "target_commitish": sha, "body": notes, "draft": True})
    path = f"/releases/{release['id']}"
    assets = {asset["name"]: asset for asset in release["assets"]}
    require(set(assets).issubset({p.name for p in files}), "Unexpected draft attachment")
    for item in files:
        blob = item.read_bytes()
        if item.name not in assets:
            assets[item.name] = request(f"{path}/assets?name={item.name}", blob, upload=True)
        asset = assets[item.name]
        require(asset["state"] == "uploaded" and asset["size"] == len(blob) and
                asset["digest"] == "sha256:" + hashlib.sha256(blob).hexdigest(),
                f"Remote asset verification failed for {item.name}")
        print("Verified", item.name, asset["digest"])
    published = request(path, {"draft": False, "prerelease": False}, method="PATCH")
    require(not published["draft"] and published["published_at"] and
            {f["name"] for f in published["assets"]} == set(assets), "Publication incomplete")
    print(published["html_url"])


if __name__ == "__main__":
    if sys.argv[1:] == ["--check"]:
        prepare(os.environ["RELEASE_TAG"])
    else:
        publish(os.environ["RELEASE_TAG"])
