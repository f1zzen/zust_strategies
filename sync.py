#!/usr/bin/env python3
"""Синхронизация стратегий с flowseal/zapret-discord-youtube.

    sync.py <папка upstream> 1   ветка zapret1 -> корень репозитория
    sync.py <папка upstream> 2   ветка main (zapret2) -> zapret2/
"""

import hashlib
import json
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
RAW = "https://github.com/f1zzen/zust_strategies/raw/refs/heads/main/"

ENGINES = {
    "1": {"marker": 'winws.exe"', "dest": ROOT, "raw": RAW},
    "2": {"marker": 'winws2.exe"', "dest": ROOT / "zapret2", "raw": RAW + "zapret2/"},
}

# встроенный lua-код в стратегиях не пропускаем: движок работает от SYSTEM/root
ZERO_BLOB = re.compile(r'--lua-init="(\w+)=string\.rep\(string\.char\(0\),(\d+)\)"')
LUA_INIT = re.compile(r"--lua-init=(\S+)")


def natural_key(name: str):
    # general <- general (ALT) <- general (ALT2) <- general (ALT10)
    stem = re.sub(r"[()]", "", name.rsplit(".", 1)[0]).lower()
    return [int(p) if p.isdigit() else p for p in re.split(r"(\d+)", stem)]


def convert(bat: str, marker: str) -> tuple[str | None, str | None]:
    idx = bat.find(marker)
    if idx < 0:
        return None, f"нет запуска {marker[:-1]}"
    args = bat[idx + len(marker):].replace("\r\n", "\n").replace("^!", "!").strip()
    args = ZERO_BLOB.sub(lambda m: f"--blob={m[1]}:0x{'00' * int(m[2])}", args)
    for value in LUA_INIT.findall(args):
        if not value.startswith('@"%LUA%'):
            return None, f"встроенный lua-код: {value[:60]}"
    return args + "\n", None


def write_if_changed(path: Path, data: bytes) -> bool:
    if path.exists() and path.read_bytes() == data:
        return False
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    return True


def main() -> int:
    if len(sys.argv) != 3 or sys.argv[2] not in ENGINES:
        print(__doc__)
        return 2
    up = Path(sys.argv[1]).resolve()
    engine = ENGINES[sys.argv[2]]
    dest: Path = engine["dest"]
    state_file = dest / "upstream.json"

    state = json.loads(state_file.read_text("utf-8")) if state_file.exists() else {}
    previously_generated = set(state.get("strategies", []))
    changes: list[str] = []

    # стратегии
    generated: dict[str, str] = {}
    for bat in sorted(up.glob("general*.bat")):
        args, error = convert(bat.read_text("utf-8", errors="replace"), engine["marker"])
        if args is None:
            print(f"пропуск {bat.name}: {error}", file=sys.stderr)
            changes.append(f"пропущена: {bat.name} ({error})")
            continue
        generated[bat.stem + ".zapret"] = args
    if not generated:
        print("в upstream не найдено ни одной стратегии — что-то сломалось", file=sys.stderr)
        return 1

    # bin
    upstream_bins = {p.name: p.read_bytes() for p in (up / "bin").glob("*.bin")}
    local_bins = {p.name for p in dest.glob("*.bin")}
    available_bins = local_bins | set(upstream_bins)

    # проверка ссылок
    custom = sorted(
        (p.name for p in dest.glob("*.zapret")
         if p.name not in generated and p.name not in previously_generated),
        key=natural_key,
    )
    all_texts = dict(generated)
    for name in custom:
        all_texts[name] = (dest / name).read_text("utf-8", errors="replace")
    blobs_lua = up / "lua" / "blobs.lua"
    if blobs_lua.exists():
        all_texts["lua/blobs.lua"] = blobs_lua.read_text("utf-8", errors="replace")
    missing = {}
    for name, text in all_texts.items():
        refs = re.findall(r"%BIN%([^\"\s]+)", text) + re.findall(r'"([\w.-]+\.bin)"', text)
        for ref in refs:
            if ref not in available_bins:
                missing.setdefault(ref, []).append(name)
    if missing:
        for ref, users in missing.items():
            print(f"нет файла {ref}, нужен для: {', '.join(users)}", file=sys.stderr)
        return 1

    # запись
    for name, args in generated.items():
        if write_if_changed(dest / name, args.encode("utf-8")):
            changes.append(f"стратегия: {name}")
    for name in sorted(previously_generated - set(generated)):
        path = dest / name
        if path.exists():
            path.unlink()
            changes.append(f"удалена (нет в upstream): {name}")

    for name, data in upstream_bins.items():
        if write_if_changed(dest / name, data):
            changes.append(f"bin: {name}")

    for p in sorted((up / "lists").glob("*.txt")):
        if write_if_changed(dest / "lists" / p.name, p.read_bytes()):
            changes.append(f"список: {p.name}")

    # lua - только образец для сверки: приложение возит свои копии
    lua_files = sorted((up / "lua").glob("*.lua"))
    lua_hash = hashlib.sha256()
    for p in lua_files:
        data = p.read_bytes()
        lua_hash.update(p.name.encode() + b"\0" + data)
        if write_if_changed(dest / "lua" / p.name, data):
            changes.append(f"lua: {p.name}")
    if lua_files:
        for p in sorted((dest / "lua").glob("*.lua")):
            if not (up / "lua" / p.name).exists():
                p.unlink()
                changes.append(f"удалён lua (нет в upstream): {p.name}")

    strategies = sorted(generated, key=natural_key) + custom
    write_if_changed(dest / "list", ("\n".join(strategies) + "\n").encode())
    bins = sorted(p.name for p in dest.glob("*.bin"))
    write_if_changed(dest / "list_bin", ("\n".join(engine["raw"] + b for b in bins) + "\n").encode())

    def git(*args):
        r = subprocess.run(["git", "-C", str(up), *args], capture_output=True, text=True)
        return r.stdout.strip() or None

    version_file = up / ".service" / "version.txt"
    new_state = {
        "source": "https://github.com/flowseal/zapret-discord-youtube",
        "version": version_file.read_text().strip() if version_file.exists() else None,
        "commit": git("rev-parse", "HEAD"),
        "commitDate": git("log", "-1", "--format=%cI"),
        "strategies": sorted(generated, key=natural_key),
    }
    if lua_files:
        new_state["lua"] = lua_hash.hexdigest()
    # онли изменения в коммит
    if changes or new_state["strategies"] != state.get("strategies"):
        state_file.write_text(json.dumps(new_state, ensure_ascii=False, indent=2) + "\n", "utf-8")

    print("\n".join(changes) if changes else "изменений нет")
    return 0


if __name__ == "__main__":
    sys.exit(main())
