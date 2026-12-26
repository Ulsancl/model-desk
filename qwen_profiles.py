"""Qwen4 Unbound v1.3 local profiles. No global adapter writes or remote paths."""
import hashlib
import math
import os
from pathlib import Path
import stat

# Pinned to the four files in qwen4-local-setup; r16 already includes the 0.25 scaling.
ADAPTERS = {
    "r16": ("Unbound-code-agent-r16-s025.gguf", "e1c880ded00d9d0b9676f1ca110798d05fbfdc05953989bff64ffffe1c6637bd"),
    "v2-r32": ("Unbound-v13-code-agent-v2-r32.gguf", "1db229c10c0eaf6aa362c323b7dad45b887f5bc5860ea19d5903630326d27d02"),
    "v3-main": ("Unbound-v13-code-agent-v3-main-r64.gguf", "cff2725c5f0b96c8b241b5d99e93e88161aac41e75817ca2cceee1c9fbcaceec"),
    "v3-focus": ("Unbound-v13-code-agent-v3-focus-r64.gguf", "f3d17cce9438d2d93437df6f9e1118f9979aa7c2a7f36f98c8286f9d4a01fa31"),
}
DEFAULT = {"adapter": "stock", "sampling": "stock", "budget": -1}


def normalize_profile(profile=None):
    if profile is None:
        return DEFAULT.copy()
    if not isinstance(profile, dict) or profile.keys() - DEFAULT.keys():
        raise ValueError("Qwen4 프로필 설정을 확인하세요.")
    p = {**DEFAULT, **profile}
    if p["adapter"] not in ("stock", *ADAPTERS) or p["sampling"] not in ("stock", "experimental"):
        raise ValueError("지원하지 않는 Qwen4 어댑터 또는 샘플링입니다.")
    if type(p["budget"]) is not int or not -1 <= p["budget"] <= 1048576:
        raise ValueError("추론 예산은 -1 또는 0~1048576 정수로 입력하세요.")
    return p


def thread_profile(turns, requested=None, branch=None):
    last = next((t for t in reversed(turns) if t.get("model") == "qwen"), None)
    previous = normalize_profile((last.get("details") or {}).get("qwen_profile") if last else None)
    if requested is None:
        return previous
    normalize_profile(requested)
    current = {**previous, **requested}
    if last and not branch and current["adapter"] != previous["adapter"]:
        raise ValueError("어댑터를 바꾸려면 질문을 수정해 분기하거나 새 대화를 시작하세요.")
    return current


def recommend(task):
    """Suggestions only. No automatic switch or assertion about measured quality."""
    return {"review": "v3-focus", "fix": "v3-focus", "agent": "v3-main",
            "code": "v2-r32", "plan": "r16"}.get(task, "stock")


def verified_files():
    local = os.environ.get("LOCALAPPDATA")
    if not local or not Path(local).is_absolute() or local.startswith(("\\\\", "//")):
        return {}
    root = Path(local) / "q4adapter"
    if "," in str(root):
        return {}
    found = {}
    for key, (leaf, digest) in ADAPTERS.items():
        path = root / leaf
        try:
            for part in (root, path):
                s = part.lstat()
                if stat.S_ISLNK(s.st_mode) or getattr(s, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT:
                    raise ValueError("link")
            if not stat.S_ISREG(s.st_mode) or s.st_size > 4 * 1024**2:
                continue
            with path.open("rb") as f:
                if hashlib.sha256(f.read(4 * 1024**2 + 1)).hexdigest() == digest:
                    found[key] = path
        except (OSError, ValueError):
            continue
    return found


def launch_args():
    files = verified_files()
    return ["--lora", ",".join(map(str, files.values())), "--lora-init-without-apply"] if files else []


def registry(rows):
    if not isinstance(rows, list) or len(rows) > 512:
        raise RuntimeError("Qwen4 어댑터 목록 형식 오류")
    checked = {os.path.normcase(str(p)): k for k, p in verified_files().items()}
    ids, paths, result = set(), set(), []
    for r in rows:
        if not isinstance(r, dict):
            raise RuntimeError("Qwen4 어댑터 정보 오류")
        i, path, scale = r.get("id"), r.get("path"), r.get("scale")
        if (type(i) is not int or not 0 <= i <= 2147483647 or i in ids or not isinstance(path, str)
                or not path or os.path.normcase(path) in paths or type(scale) not in (float, int)
                or not -1e10 < scale < 1e10 or not math.isfinite(scale)):
            raise RuntimeError("Qwen4 어댑터의 ID·경로·배율을 확인하세요.")
        ids.add(i)
        paths.add(os.path.normcase(path))
        key = checked.get(os.path.normcase(path))
        result.append(dict(adapter=key, id=i, file=ADAPTERS[key][0] if key else None,
                           scale=scale, verified=key is not None))
    return dict(registered=result, default="custom" if any(r["scale"] for r in result) else "stock")


def configure(payload, profile, info):
    p = normalize_profile(profile)
    effort = payload["reasoning_effort"]
    if effort == "off":
        payload["reasoning_effort"] = "none"
    if p["sampling"] == "experimental":
        if effort == "off":
            payload.update(temperature=0.7, top_p=0.80, presence_penalty=1.5)
        else:
            payload.update(temperature=1.0, top_p=0.95, presence_penalty=0)
    if p["budget"] >= 0 and effort != "off":
        if payload.get("max_tokens") and p["budget"] >= payload["max_tokens"]:
            raise ValueError("답변 공간을 위해 추론 예산을 전체 출력 한도보다 작게 설정하세요.")
        payload["reasoning_budget_tokens"] = p["budget"]
    rows, key = info["registered"], p["adapter"]
    if key != "stock":
        row = next((r for r in rows if r["adapter"] == key and r["verified"]), None)
        if row is None:
            raise RuntimeError("선택한 Qwen4 어댑터의 등록 및 파일 검증을 확인하세요.")
        payload["lora"] = [dict(id=row["id"], scale=1)]
    elif rows:
        # An empty list inherits server defaults, even when those defaults are nonzero.
        payload["lora"] = [dict(id=rows[0]["id"], scale=0)]
    return dict(adapter=key, selection=payload.get("lora", []), confirmed=False,
                registered=len(rows), default=info["default"])


def confirm_selection(meta, reply):
    """Only an explicit per-response echo counts, never a successful HTTP status."""
    if "lora" in reply and meta["selection"]:
        actual = reply["lora"]
        if (not isinstance(actual, list) or len(actual) != 1 or not isinstance(actual[0], dict)
                or type(actual[0].get("id")) is not int or type(actual[0].get("scale")) not in (int, float)
                or any(actual[0].get(k) != v for k, v in meta["selection"][0].items())):
            raise RuntimeError("Qwen4 응답의 어댑터가 요청과 다릅니다.")
        meta["confirmed"] = True
    return meta
