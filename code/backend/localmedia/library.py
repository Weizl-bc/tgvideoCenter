import hashlib
import json
import os
import stat
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path

from .storage import now
from .volume import MediaError, kind_of


def timestamp(value, fallback=None):
    try:
        if isinstance(value, (float, int)):
            date = datetime.fromtimestamp(value, timezone.utc)
        else:
            date = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
            if date.tzinfo is None:
                date = date.replace(tzinfo=timezone.utc)
        return date.astimezone(timezone.utc).isoformat()
    except (ValueError, TypeError, OverflowError, OSError):
        return fallback


def legacy_media(message):
    media = message.get("media") or {}
    if not isinstance(media, dict):
        return None
    if media.get("_") == "MessageMediaPhoto" or media.get("photo"):
        photo = media.get("photo") or {}
        if not isinstance(photo, dict):
            return None
        return ("photo", None, None, str(photo.get("id") or ""))
    doc = media.get("document") or {}
    if not isinstance(doc, dict):
        return None
    attrs = doc.get("attributes") or []
    attrs = [a for a in attrs if isinstance(a, dict)]
    mime = str(doc.get("mime_type") or "")
    video = mime.startswith("video/") or any(a.get("_") == "DocumentAttributeVideo" for a in attrs)
    if not video and not mime.startswith("image/"):
        return None
    name = next((a.get("file_name") for a in attrs if a.get("_") == "DocumentAttributeFilename"), None)
    return ("video" if video else "photo", name, doc.get("size"), str(doc.get("id") or ""))


def safe_json(directory_fd: int, name: str):
    try:
        fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory_fd)
        with os.fdopen(fd, "rb") as handle:
            info = os.fstat(handle.fileno())
            if not stat.S_ISREG(info.st_mode) or info.st_size > 16 * 1024 ** 2:
                return None
            return json.load(handle)
    except (OSError, ValueError, UnicodeError):
        return None


def first_line(value) -> str:
    if not isinstance(value, str):
        return ""
    for line in value.splitlines():
        cleaned = line.strip()
        if cleaned:
            return cleaned[:160]
    return ""


def _message_order(date_value, mid):
    text = str(mid or "")
    return (date_value or "", 0 if text.isdigit() else 1, int(text) if text.isdigit() else 0, text)


def _group_title(entries) -> str:
    valid = [entry for entry in entries if entry[2]]
    if not valid:
        return ""
    valid.sort(key=lambda entry: _message_order(entry[0], entry[1]))
    return valid[0][2]


def _message_text(msg) -> str:
    value = msg.get("message")
    if not isinstance(value, str) or not value.strip():
        value = msg.get("text")
    if not isinstance(value, str) or not value.strip():
        value = msg.get("caption")
    return value if isinstance(value, str) else ""


def _channel_of(msg) -> str:
    peer = msg.get("peer_id")
    if isinstance(peer, dict):
        return str(peer.get("channel_id") or peer.get("chat_id") or msg.get("channel_id") or "")
    return str(msg.get("channel_id") or (peer if isinstance(peer, int) else "") or "")


def _is_generic_media_name(title: str, relative_path: str) -> bool:
    name = Path(relative_path).name
    return not first_line(title) or title == name or (
        name.lower().startswith("media.") or name.lower().startswith("media-")
    ) and title == name


def sync_file_metadata(con, store, snapshot: str | None = None) -> bool:
    """将活动快照消息的文字、组消息标题与时间同步到本地 files 显示字段，不改变 links 置信度。"""
    snapshot = snapshot or store.get("active_snapshot")
    if not snapshot:
        return False
    messages = [dict(r) for r in con.execute("SELECT * FROM messages WHERE snapshot_id=?", (snapshot,)).fetchall()]
    if not messages:
        return False
    grouped = {}
    for msg in messages:
        gid = str(msg["grouped_id"] or "").strip()
        line = first_line(msg["caption"])
        if gid and line:
            grouped.setdefault((msg["channel_id"], gid), []).append((msg["sent_at"], msg["id"], line))
    group_titles = {key: _group_title(entries) for key, entries in grouped.items()}
    dashboard = {}
    for row in con.execute("SELECT id,relative_path,kind,title,caption,group_title,sent_at FROM files WHERE available=1").fetchall():
        parts = Path(row[1]).parts
        if len(parts) == 3 and parts[0] == "dashboard_downloads":
            dashboard.setdefault(parts[1], []).append(row)
    updated = False

    def apply(row, msg, verified: bool):
        nonlocal updated
        fid, rel, kind, cur_title, cur_caption, cur_group, cur_sent = row
        msg_caption = msg["caption"] or ""
        msg_line = first_line(msg_caption)
        gid = str(msg["grouped_id"] or "").strip()
        grp_title = group_titles.get((msg["channel_id"], gid), "") if gid else ""
        msg_name = msg["name"] or ""
        new_caption = cur_caption
        new_title = cur_title
        new_group = cur_group
        new_sent = cur_sent
        if verified:
            if msg_caption and not first_line(cur_caption):
                new_caption = msg_caption
            if msg_line:
                new_title = msg_line
            elif kind == "video" and grp_title and not first_line(cur_caption):
                new_title = grp_title
            elif msg_name and _is_generic_media_name(cur_title, rel):
                new_title = msg_name
            if grp_title:
                new_group = grp_title
            if msg["sent_at"]:
                new_sent = msg["sent_at"]
        elif _is_generic_media_name(cur_title, rel) and not first_line(cur_caption):
            if msg_caption:
                new_caption = msg_caption
            if msg_line:
                new_title = msg_line
            elif kind == "video" and grp_title:
                new_title = grp_title
            elif msg_name:
                new_title = msg_name
            if grp_title and not cur_group:
                new_group = grp_title
            if msg["sent_at"] and not cur_sent:
                new_sent = msg["sent_at"]
        if (new_title, new_caption, new_group, new_sent) != (cur_title, cur_caption, cur_group, cur_sent):
            con.execute("UPDATE files SET title=?,caption=?,group_title=?,sent_at=? WHERE id=?",
                        (new_title, new_caption, new_group, new_sent, fid))
            updated = True

    seen_verified = set()
    for msg in messages:
        linked = con.execute("""SELECT f.id,f.relative_path,f.kind,f.title,f.caption,f.group_title,f.sent_at
            FROM links l JOIN files f ON f.id=l.file_id
            WHERE l.channel_id=? AND l.message_id=? AND l.media_id=? AND l.confidence='verified'
            AND f.available=1""", (msg["channel_id"], msg["id"], msg["media_id"] or "")).fetchall()
        for row in linked:
            seen_verified.add(row[0])
            apply(row, msg, True)
        for row in dashboard.get(msg["id"], []):
            if row[0] in seen_verified or row[2] != msg["kind"]:
                continue
            name = Path(row[1]).name.lower()
            if name.startswith("media.") or name.startswith("media-"):
                apply(row, msg, False)
    if updated:
        store.put(con, "media_revision", now())
    return updated


def basename(value):
    return value if isinstance(value, str) and value and Path(value).name == value and value not in (".", "..") else None


class Library:
    def __init__(self, store, volume):
        self.store = store
        self.volume = volume

    def scan(self, progress=None):
        identity = self.volume.require(bind=True)["identity"]
        root = self.volume.root
        scan_id = uuid.uuid4().hex
        count = 0
        issues = 0
        batch = []
        histories = []
        group_captions = {}
        pending_group_meta = []
        folder_fallbacks = []
        root_fd = self.volume.open_root()
        root_dev = os.fstat(root_fd).st_dev

        def fail(error):
            raise error

        def flush():
            if not batch and not histories:
                return
            with self.store.write() as con:
                for item in batch:
                    con.execute("""UPDATE links SET confidence='candidate',reason='源文件已变化，请重新核对'
                        WHERE file_id=? AND EXISTS(SELECT 1 FROM files WHERE id=? AND version<>?)""",
                                (item[0], item[0], item[5]))
                con.executemany("""
                    INSERT INTO files(id,relative_path,kind,bytes,mtime_ns,version,title,sent_at,scan_id)
                    VALUES(?,?,?,?,?,?,?,?,?)
                    ON CONFLICT(relative_path) DO UPDATE SET
                      kind=excluded.kind, bytes=excluded.bytes, mtime_ns=excluded.mtime_ns,
                      duration_ms=CASE WHEN files.version=excluded.version THEN files.duration_ms END,
                      codec=CASE WHEN files.version=excluded.version THEN files.codec END,
                      width=CASE WHEN files.version=excluded.version THEN files.width END,
                      height=CASE WHEN files.version=excluded.version THEN files.height END,
                      version=excluded.version, available=1, scan_id=excluded.scan_id
                """, batch)
                for channel, mid, media_id, fid, caption, sent in histories:
                    con.execute("""
                        INSERT INTO links VALUES(?,?,?,?,?,?,?,NULL)
                        ON CONFLICT(channel_id,message_id,media_id,file_id) DO UPDATE SET
                          source=excluded.source, confidence=excluded.confidence, reason=excluded.reason
                        WHERE links.source<>'manual'
                    """, (channel, mid, media_id, fid, "history", "verified", "历史文件名与大小匹配"))
                    con.execute("UPDATE files SET caption=?, title=COALESCE(NULLIF(?,''),title), "
                                "sent_at=COALESCE(?,sent_at) WHERE id=?",
                                (caption, first_line(caption), sent, fid))
            batch.clear()
            histories.clear()

        try:
            for current, dirs, names, directory_fd in os.fwalk(".", follow_symlinks=False, onerror=fail, dir_fd=root_fd):
                folder = root / current
                allowed_dirs = []
                for name in dirs:
                    if name.startswith("."):
                        continue
                    info = os.stat(name, dir_fd=directory_fd, follow_symlinks=False)
                    if stat.S_ISDIR(info.st_mode) and info.st_dev == root_dev:
                        allowed_dirs.append(name)
                dirs[:] = allowed_dirs
                candidates = []
                for name in names:
                    path = folder / name
                    kind = kind_of(path)
                    if name.startswith(".") or not kind:
                        continue
                    info = os.stat(name, dir_fd=directory_fd, follow_symlinks=False)
                    if not stat.S_ISREG(info.st_mode) or info.st_size <= 0 or info.st_dev != root_dev:
                        continue
                    relative = str(path.relative_to(root))
                    fid = hashlib.sha256((identity + "\0" + relative).encode()).hexdigest()[:32]
                    version = hashlib.sha256(f"{info.st_size}:{info.st_mtime_ns}".encode()).hexdigest()[:20]
                    sent = datetime.fromtimestamp(info.st_mtime, timezone.utc).isoformat()
                    batch.append((fid, relative, kind, info.st_size, info.st_mtime_ns, version, name, sent, scan_id))
                    candidates.append((name, kind, info.st_size, fid))
                    count += 1
                raw = safe_json(directory_fd, "data.json") or safe_json(directory_fd, "message.json")
                if raw is not None:
                    entries = safe_json(directory_fd, "media.json")
                    if entries is None:
                        entries = []
                    if not isinstance(entries, list):
                        entries = [entries] if isinstance(entries, dict) else []
                    messages = raw if isinstance(raw, list) else [raw]
                    parsed = [(m, legacy_media(m)) for m in messages if isinstance(m, dict)]
                    folder_groups = set()
                    folder_captions = []
                    matched_fids = set()
                    for msg, info in parsed:
                        if not isinstance(msg, dict) or not isinstance(msg.get("id"), (int, str)):
                            continue
                        channel = _channel_of(msg)
                        if not channel:
                            continue
                        raw_group = msg.get("grouped_id")
                        group_id = str(raw_group).strip() if raw_group not in (None, "") else ""
                        caption = _message_text(msg)
                        caption_line = first_line(caption)
                        sent_at = timestamp(msg.get("date"))
                        if group_id:
                            folder_groups.add((channel, group_id))
                        if caption_line:
                            folder_captions.append((sent_at, str(msg["id"]), caption_line, channel, group_id))
                        if group_id and caption_line:
                            group_captions.setdefault((channel, group_id), []).append((sent_at, str(msg["id"]), caption_line))
                        if not info:
                            # 旧脚本的记录可能只有文件名和路径，路径仅取同目录文件名。
                            original = basename(msg.get("file_name"))
                            if not original and isinstance(msg.get("file_path"), str):
                                original = basename(Path(msg["file_path"]).name)
                            matches = [c for c in candidates if c[0] == original
                                       and (not msg.get("file_size") or c[2] == msg["file_size"])]
                            if len(matches) == 1:
                                matched_fids.add(matches[0][3])
                                if caption_line:
                                    flush()
                                    with self.store.write() as con:
                                        con.execute("UPDATE files SET caption=?,title=? WHERE id=?",
                                                    (caption, caption_line, matches[0][3]))
                                if group_id:
                                    pending_group_meta.append((matches[0][3], channel, group_id))
                            continue
                        kind, original, size, media_id = info
                        try:
                            size = int(size) if size else None
                        except (TypeError, ValueError):
                            size = None
                        names_to_check = {basename(original)} - {None}
                        unique_name = original and sum(1 for _, i in parsed if i and i[1] == original) == 1
                        for entry in entries:
                            if isinstance(entry, dict):
                                n = basename(entry.get("fileName") or entry.get("file_name"))
                                same_identity = (str(entry.get("message_id") or "") == str(msg["id"])
                                                 or bool(media_id and str(entry.get("media_id") or "") == media_id))
                                if n and ((unique_name and original == n) or same_identity):
                                    names_to_check.add(n)
                                if (n and kind == "photo" and not original and len(parsed) == 1
                                        and len(entries) == 1 and media_id):
                                    names_to_check.add(n)
                        matches = [c for c in candidates if c[0] in names_to_check and c[1] == kind
                                   and (not size or c[2] == int(size))]
                        if len(matches) == 1 and kind == "photo":
                            try:
                                from PIL import Image
                                relative = str((folder / matches[0][0]).relative_to(root))
                                with self.volume.open_file(relative) as handle, Image.open(handle) as image:
                                    image.verify()
                            except Exception:
                                matches = []
                        if len(matches) == 1 and media_id:
                            matched_fids.add(matches[0][3])
                            histories.append((channel, str(msg["id"]), media_id, matches[0][3],
                                              caption, sent_at))
                            if group_id:
                                pending_group_meta.append((matches[0][3], channel, group_id))
                    # 目录内消息属于同一消息组或只有唯一文字时，仅补充未匹配视频的展示标题（不影响 links 校验）。
                    unmatched_media = [c for c in candidates if c[3] not in matched_fids]
                    if unmatched_media:
                        unique_group = next(iter(folder_groups)) if len(folder_groups) == 1 else None
                        single_caption = (
                            _group_title((e[0], e[1], e[2]) for e in folder_captions)
                            if (unique_group or (not folder_groups and len(folder_captions) == 1)) else ""
                        )
                        if unique_group or single_caption:
                            for _, kind, _, fid in unmatched_media:
                                folder_fallbacks.append((fid, kind, unique_group, single_caption))
                    if not isinstance(raw, (list, dict)):
                        issues += 1
                if len(batch) >= 200:
                    flush()
                    if progress:
                        progress(count)
            flush()
            self.volume.require()
            resolved_groups = {key: _group_title(entries) for key, entries in group_captions.items()}
            with self.store.write() as con:
                con.execute("UPDATE files SET available=0 WHERE scan_id IS NULL OR scan_id<>?", (scan_id,))
                for fid, channel, group_id in pending_group_meta:
                    title = resolved_groups.get((channel, group_id))
                    if not title:
                        continue
                    row = con.execute("SELECT kind,caption FROM files WHERE id=?", (fid,)).fetchone()
                    if not row:
                        continue
                    if row[0] == "video" and not first_line(row[1]):
                        con.execute("UPDATE files SET title=?,group_title=? WHERE id=?", (title, title, fid))
                    else:
                        con.execute("UPDATE files SET group_title=? WHERE id=?", (title, fid))
                for fid, kind, unique_group, single_caption in folder_fallbacks:
                    title = resolved_groups.get(unique_group, "") if unique_group else ""
                    title = title or single_caption
                    if not title:
                        continue
                    row = con.execute("SELECT kind,title,caption,relative_path FROM files WHERE id=?", (fid,)).fetchone()
                    if not row or first_line(row[2]):
                        continue
                    if row[0] == "video" and _is_generic_media_name(row[1], row[3]):
                        con.execute("UPDATE files SET title=?,group_title=COALESCE(NULLIF(?,''),group_title) WHERE id=?",
                                    (title, resolved_groups.get(unique_group, "") if unique_group else single_caption, fid))
                    elif unique_group or single_caption:
                        con.execute("UPDATE files SET group_title=COALESCE(group_title,?) WHERE id=?", (title, fid))
                self.store.put(con, "last_scan", now())
                self.store.put(con, "scan_count", str(count))
            self.reconcile()
        except (OSError, MediaError) as exc:
            flush()
            raise MediaError("scan_interrupted", "扫描中断，已保留上次索引", 503) from exc
        finally:
            os.close(root_fd)
        if progress:
            progress(count)
        return {"count": count, "issues": issues}

    def reconcile(self):
        """仅以消息身份和大小核对看板目录；未确认的历史候选保留待核对。"""
        snapshot = self.store.get("active_snapshot")
        if not snapshot:
            return
        messages = self.store.all("SELECT * FROM messages WHERE snapshot_id=?", (snapshot,))
        files = self.store.all("SELECT id,relative_path,kind,bytes FROM files WHERE available=1")
        dashboard = {}
        for f in files:
            parts = Path(f["relative_path"]).parts
            if len(parts) == 3 and parts[0] == "dashboard_downloads":
                dashboard.setdefault(parts[1], []).append(f)
        with self.store.write() as con:
            refs = self.store.all("""SELECT r.*,m.channel_id,m.media_id,m.expected_bytes,m.kind,f.id file_id,
                f.bytes FROM legacy_refs r JOIN messages m ON m.snapshot_id=r.snapshot_id AND m.id=r.message_id
                JOIN files f ON f.relative_path=r.relative_path AND f.kind=m.kind AND f.available=1
                WHERE r.snapshot_id=?""", (snapshot,))
            for ref in refs:
                verified = ref["verified_hint"] and ref["expected_bytes"] and ref["bytes"] == ref["expected_bytes"]
                con.execute("INSERT OR IGNORE INTO links VALUES(?,?,?,?,?,?,?,NULL)",
                            (ref["channel_id"], ref["message_id"], ref["media_id"] or "", ref["file_id"],
                             "legacy", "verified" if verified else "candidate", "旧看板文件需要核对" if not verified else "旧看板记录与大小匹配"))
            for msg in messages:
                for f in dashboard.get(msg["id"], []):
                    if f["kind"] != msg["kind"]:
                        continue
                    name = Path(f["relative_path"]).name
                    if not (name.startswith("media.") or name.startswith("media-")):
                        continue
                    if msg["expected_bytes"] and f["bytes"] == msg["expected_bytes"]:
                        con.execute("INSERT OR IGNORE INTO links VALUES(?,?,?,?,?,?,?,NULL)",
                                    (msg["channel_id"], msg["id"], msg["media_id"] or "", f["id"],
                                     "dashboard", "verified", "消息目录与文件大小匹配"))
                    else:
                        con.execute("INSERT OR IGNORE INTO links VALUES(?,?,?,?,?,?,?,NULL)",
                                    (msg["channel_id"], msg["id"], msg["media_id"] or "", f["id"],
                                     "dashboard", "candidate", "文件大小未知或不匹配"))
            sync_file_metadata(con, self.store, snapshot)

    def _snapshot_group_title(self, channel, grouped_id):
        gid = str(grouped_id or "").strip()
        snapshot = self.store.get("active_snapshot")
        if not gid or not snapshot:
            return ""
        rows = self.store.all("""SELECT id,sent_at,caption FROM messages
            WHERE snapshot_id=? AND channel_id=? AND grouped_id=?""", (snapshot, channel, gid))
        return _group_title((r["sent_at"], r["id"], first_line(r["caption"])) for r in rows)

    def register(self, relative, msg, channel):
        with self.volume.open_file(relative) as handle:
            info = os.fstat(handle.fileno())
        identity = self.volume.require()["identity"]
        fid = hashlib.sha256((identity + "\0" + relative).encode()).hexdigest()[:32]
        version = hashlib.sha256(f"{info.st_size}:{info.st_mtime_ns}".encode()).hexdigest()[:20]
        caption = msg.get("caption") or ""
        group_title = self._snapshot_group_title(channel, msg.get("grouped_id"))
        title = first_line(caption) or (group_title if msg["kind"] == "video" else "") or (msg.get("name") or Path(relative).name)
        with self.store.write() as con:
            con.execute("""INSERT INTO files(id,relative_path,kind,bytes,mtime_ns,version,title,caption,group_title,sent_at)
                VALUES(?,?,?,?,?,?,?,?,?,?) ON CONFLICT(relative_path) DO UPDATE SET
                bytes=excluded.bytes,mtime_ns=excluded.mtime_ns,version=excluded.version,
                available=1,title=excluded.title,caption=excluded.caption,
                group_title=COALESCE(excluded.group_title,files.group_title),sent_at=excluded.sent_at""",
                        (fid, relative, msg["kind"], info.st_size, info.st_mtime_ns, version,
                         title, caption, group_title or None, msg.get("sent_at")))
            con.execute("INSERT OR REPLACE INTO links VALUES(?,?,?,?,?,?,?,NULL)",
                        (channel, msg["id"], msg.get("media_id") or "", fid, "download", "verified", "下载校验通过"))
        return fid

    def file(self, fid):
        row = self.store.one("SELECT * FROM files WHERE id=?", (fid,))
        if not row:
            raise MediaError("not_found", "媒体不存在", 404)
        return row

    def open(self, fid):
        row = self.file(fid)
        return row, self.volume.open_file(row["relative_path"], row)

    def listing(self, kind="video", q="", sort="newest", page=1, page_size=24, continuing=False):
        where = ["f.available=1", "f.kind=?"]
        args = [kind]
        if q.strip():
            where.append("""(instr(lower(f.title||' '||f.caption||' '||COALESCE(f.group_title,'')||' '||f.relative_path),lower(?))>0 OR
                EXISTS(SELECT 1 FROM links l WHERE l.file_id=f.id AND instr(l.message_id,?)>0))""")
            args.extend([q.strip(), q.strip()])
        if continuing:
            where.append("p.version=f.version AND p.position_ms>0 AND p.completed=0")
        rows = self.store.all("""
            SELECT f.*, COALESCE(p.position_ms,0) position_ms, COALESCE(p.completed,0) completed,
            (SELECT group_concat(l.channel_id||':'||l.message_id||':'||l.media_id,'|')
             FROM links l WHERE l.file_id=f.id AND l.confidence='verified') identities
            FROM files f LEFT JOIN playback p ON p.file_id=f.id AND p.version=f.version
            WHERE """ + " AND ".join(where), args)
        rows.sort(key=lambda f: (f["bytes"] if sort == "size" else (f["sent_at"] or ""), f["id"]), reverse=True)
        groups = []
        known = {}
        for row in rows:
            identities = (row["identities"] or "").split("|") if row["identities"] else []
            key = identities[0] if len(identities) == 1 else None
            if kind == "video" and key and key in known:
                groups[known[key]].append(row)
            else:
                if key:
                    known[key] = len(groups)
                groups.append([row])
        for group in groups:
            group.sort(key=lambda f: (Path(f["relative_path"]).suffix.lower() != ".mp4", f["id"]))
        total = len(groups)
        selected = groups[(page - 1) * page_size:page * page_size]
        return {"total": total, "fileCount": len(rows), "page": page, "pageSize": page_size,
                "items": [self.summary(g[0], len(g)) for g in selected]}

    @staticmethod
    def summary(row, versions=1):
        return {"id": row["id"], "kind": row["kind"], "title": row["title"], "caption": row["caption"],
                "bytes": row["bytes"], "date": row["sent_at"], "durationMs": row["duration_ms"],
                "width": row["width"], "height": row["height"], "codec": row["codec"],
                "version": row["version"], "positionMs": row.get("position_ms", 0),
                "completed": bool(row.get("completed", 0)), "versions": versions,
                "cover": f"/api/v1/media/{row['id']}/cover?v={row['version']}"}

    def detail(self, fid):
        row = self.file(fid)
        play = self.store.one("SELECT * FROM playback WHERE file_id=? AND version=?", (fid, row["version"]))
        if play:
            row.update(play)
        links = self.store.all("SELECT channel_id,message_id,media_id FROM links "
                               "WHERE file_id=? AND confidence='verified'", (fid,))
        related = []
        for link in links:
            related.extend(self.store.all("""
                SELECT DISTINCT f.* FROM files f JOIN links l ON l.file_id=f.id
                WHERE l.channel_id=? AND l.message_id=? AND l.media_id=? AND l.confidence='verified'
                AND f.available=1
            """, tuple(link.values())))
            snapshot = self.store.get("active_snapshot")
            related.extend(self.store.all("""
                SELECT DISTINCT f.* FROM messages a JOIN messages b
                ON a.channel_id=b.channel_id AND a.grouped_id=b.grouped_id AND a.snapshot_id=b.snapshot_id
                JOIN links l ON l.channel_id=b.channel_id AND l.message_id=b.id
                AND l.media_id=COALESCE(b.media_id,'') AND l.confidence='verified'
                JOIN files f ON f.id=l.file_id WHERE a.snapshot_id=? AND a.id=?
                AND a.grouped_id IS NOT NULL AND f.available=1
            """, (snapshot, link["message_id"])))
        unique = {r["id"]: self.summary(r) for r in related if r["id"] != fid}
        return {**self.summary(row), "groupTitle": row.get("group_title") or None, "related": list(unique.values())}

    def progress(self, fid, version, position, completed):
        row = self.file(fid)
        if row["version"] != version:
            raise MediaError("version", "文件版本已变化", 409)
        with self.store.write() as con:
            con.execute("INSERT OR REPLACE INTO playback VALUES(?,?,?,?,?)",
                        (fid, version, position, int(completed), now()))
