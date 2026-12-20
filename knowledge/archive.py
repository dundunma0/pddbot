"""原始聊天不可变归档（append-only）

分层约定：
    raw_chats/<source_key>/<timestamp>_<sha256前12位>_<原文件名或 source.txt>
        —— 原始来源字节的只读副本，只增不改：不覆盖、不删除、不改写已有归档。
    派生/脱敏/审核数据一律写 SQLite 的 knowledge_* / corpus_* / product_* 表。

本模块只负责“把字节原样落盘并返回清单”；DB 注册由 knowledge.service 完成。
"""
from __future__ import annotations

import hashlib
import os
import re
import time
from pathlib import Path
from typing import Any

_SAFE_NAME_RE = re.compile(r"[^0-9A-Za-z._\-\u4e00-\u9fa5]+")


def default_raw_root() -> Path:
    """默认归档根：环境变量 KNOWLEDGE_RAW_DIR > config.ROOT/raw_chats。"""
    override = (os.getenv("KNOWLEDGE_RAW_DIR") or "").strip()
    if override:
        return Path(override).expanduser().resolve()
    try:
        from core import config

        return (Path(config.ROOT) / "raw_chats").resolve()
    except Exception:
        return (Path.cwd() / "raw_chats").resolve()


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def safe_component(name: str, default: str = "source", *, max_len: int = 80) -> str:
    """把来源/文件名清洗成安全的单层路径片段（禁止目录穿越）。"""
    raw = str(name or "").strip().replace("\\", "/").split("/")[-1]
    raw = _SAFE_NAME_RE.sub("_", raw).strip("._")
    if not raw:
        raw = default
    return raw[:max_len]


class RawArchive:
    """原始字节归档器。所有写操作只新增文件，不覆盖、不删除。"""

    def __init__(self, root: Path | str | None = None) -> None:
        self.root = Path(root).resolve() if root else default_raw_root()

    # ---------- 只读查询 ----------
    def find_by_sha(self, source_key: str, sha256: str) -> Path | None:
        """在 source_key 目录下查找同 sha 的已有归档副本（不修改文件）。"""
        d = self.root / safe_component(source_key)
        if not d.is_dir():
            return None
        pattern = f"*_{sha256[:12]}_*"
        for p in sorted(d.glob(pattern)):
            if not p.is_file():
                continue
            try:
                if sha256_bytes(p.read_bytes()) == sha256:
                    return p
            except OSError:
                continue
        return None

    def relpath(self, path: Path | str) -> str:
        p = Path(path).resolve()
        try:
            return p.relative_to(self.root).as_posix()
        except ValueError:
            return str(p)

    # ---------- 追加写 ----------
    def archive_bytes(
        self,
        data: bytes,
        *,
        source: str = "import",
        original_name: str = "",
        source_key: str | None = None,
    ) -> dict[str, Any]:
        """把原始字节原样追加到归档目录。

        - 同 sha 已归档 → 不重复复制（deduped=True，返回原路径）。
        - 新字节 → 以独占方式创建新文件（已存在即报错，绝不覆盖）。
        返回：sha256, stored_path(绝对路径), relative_path, byte_size, deduped,
              source_key, original_name, archived_at。
        """
        if not isinstance(data, (bytes, bytearray)):
            raise TypeError("data 必须是 bytes")
        data = bytes(data)
        sha = sha256_bytes(data)
        skey = safe_component(source_key or source or "import", "import")
        existing = self.find_by_sha(skey, sha)
        if existing is not None:
            return {
                "sha256": sha,
                "stored_path": str(existing),
                "relative_path": self.relpath(existing),
                "byte_size": existing.stat().st_size,
                "deduped": True,
                "source_key": skey,
                "original_name": original_name,
                "archived_at": int(time.time()),
            }

        target_dir = self.root / skey
        target_dir.mkdir(parents=True, exist_ok=True)
        ts = time.strftime("%Y%m%d-%H%M%S", time.localtime())
        # 毫秒追加在时间戳后避免同一秒内两个不同内容重名；文件名仍含 sha 前 12 位
        ms = int((time.time() % 1) * 1000)
        base = safe_component(original_name or f"{skey}.txt", "source.txt", max_len=90)
        fname = f"{ts}{ms:03d}_{sha[:12]}_{base}"
        dest = target_dir / fname
        # 独占创建，绝不覆盖已有归档
        with open(dest, "xb") as f:
            f.write(data)
        try:
            if dest.stat().st_size != len(data):
                raise OSError("归档写入字节数不一致")
        except OSError:
            raise
        return {
            "sha256": sha,
            "stored_path": str(dest),
            "relative_path": self.relpath(dest),
            "byte_size": len(data),
            "deduped": False,
            "source_key": skey,
            "original_name": original_name,
            "archived_at": int(time.time()),
        }

    def read_archived(self, stored_path: str | Path) -> bytes:
        """读取归档副本（只读）。"""
        p = Path(stored_path)
        if not p.is_file():
            raise FileNotFoundError(f"归档文件不存在: {p}")
        return p.read_bytes()


__all__ = [
    "RawArchive",
    "default_raw_root",
    "safe_component",
    "sha256_bytes",
]
