import json
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
VERSION = "0.172.0"

tasks = json.loads(
    (ROOT / "metadata/batch1.json").read_text()
)

images = sorted({
    t["docker_image"]
    for t in tasks
})

mapping = {}
errors = []

for image in images:

    name = image.split("/")[-1]
    name = name.split("@")[0]
    name = name.split(":")[0]
    name = name.replace("swe-skills-bench-", "")

    target = f"rgkp-codex-{name}:{VERSION}"

    user = "root" if name == "pytorch" else "dev"

    print("\n===== BUILD:", target, "=====", flush=True)

    result = subprocess.run([
        "docker", "build",
        "--platform", "linux/amd64",
        "--build-arg", f"BASE_IMAGE={image}",
        "--build-arg", f"ORIGINAL_USER={user}",
        "-t", target,
        "-f", str(ROOT / "docker/codex/Dockerfile"),
        str(ROOT / "docker/codex")
    ])

    if result.returncode != 0:
        errors.append(image)
        print("[ERROR]", image)
        continue

    check = subprocess.run([
        "docker", "run", "--rm",
        "--platform", "linux/amd64",
        "--entrypoint", "/bin/sh",
        target,
        "-c", "id && codex --version"
    ])

    if check.returncode != 0:
        errors.append(image)
        continue

    mapping[image] = target
    print("[COMPLETED]", target)

output = ROOT / "configs/codex_images.json"

output.write_text(
    json.dumps(mapping, indent=2)
)

print("\n===== BUILD SUMMARY =====")
print("Successful:", len(mapping))
print("Errors:", len(errors))

for image in errors:
    print("[ERROR]", image)

print("Mapping saved to:", output)
