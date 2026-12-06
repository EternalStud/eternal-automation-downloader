"""
Unified Telegram Media Delivery Engine.
Handles grouped albums (sendMediaGroup), HTTP Bot API transfers (<49 MB),
MTProto large transfers (>=49 MB up to 4 GB), thumbnails, and error propagation.
"""

import os
import json
from config import ADMIN_HANDLE, OWNER_ID
from telegram_api import tg, send_msg, delete_msg, edit_msg
from downloader import (
    clean_media_title,
    format_caption,
    format_clean_audio_filename,
    format_clean_video_filename,
    generate_video_thumbnail,
    get_video_metadata,
    is_job_cancelled,
    DownloadCancelledException,
)
from mtproto_uploader import mtproto_uploader

AUDIO_EXTENSIONS = (".mp3", ".m4a", ".wav", ".ogg", ".opus", ".aac", ".flac")
VIDEO_EXTENSIONS = (".mp4", ".mov", ".mkv", ".webm")
IMAGE_EXTENSIONS = (".jpg", ".jpeg", ".png", ".webp", ".gif")
GROUPABLE_EXTENSIONS = (".jpg", ".jpeg", ".png", ".mp4", ".mov")


def _audio_mime_for_ext(ext: str) -> str:
    if ext == ".mp3":
        return "audio/mpeg"
    if ext == ".ogg" or ext == ".opus":
        return "audio/ogg"
    if ext == ".wav":
        return "audio/wav"
    return "audio/mp4"


def deliver_single_media_item(
    item,
    chat_id,
    force_audio=False,
    progress_msg_id=None,
    job_id=None,
    default_title="Media",
):
    """
    Delivers a single local media item to Telegram via HTTP Bot API (<49 MB)
    or MTProto (>=49 MB up to 4 GB). Returns (sent_count, large_notice_sent).
    """
    if job_id and is_job_cancelled(job_id):
        raise DownloadCancelledException("Download cancelled by user.")

    file_path = item[0]
    raw_title = item[1] if len(item) > 1 and item[1] else default_title
    is_audio_fallback = item[2] if len(item) > 2 else False

    if not file_path or not os.path.exists(file_path):
        return 0, False

    ext = os.path.splitext(file_path)[1].lower()
    is_video = ext in VIDEO_EXTENSIONS
    is_audio = ext in AUDIO_EXTENSIONS or is_audio_fallback or force_audio

    caption_text = format_caption(
        raw_title,
        file_path,
        is_audio_fallback=is_audio_fallback,
        is_explicit_audio=force_audio or is_audio,
    )
    data_dict = {"chat_id": chat_id, "parse_mode": "HTML"}
    if caption_text:
        data_dict["caption"] = caption_text

    fsize = os.path.getsize(file_path)
    thumb_file = generate_video_thumbnail(file_path) if (is_video and not is_audio) else None
    v_meta = get_video_metadata(file_path) if (is_video and not is_audio) else {}

    try:
        if fsize >= 49 * 1024 * 1024:
            is_owner = bool(OWNER_ID and str(chat_id) == str(OWNER_ID))
            if fsize > 2000 * 1024 * 1024:
                if not is_owner:
                    delete_msg(chat_id, progress_msg_id)
                    send_msg(
                        chat_id,
                        f"⚠️ <b>Large File Delivery Notice ({fsize // (1024 * 1024)} MB)</b>\n\n"
                        f"Files exceeding 2 GB are exclusively reserved for the Admin ({ADMIN_HANDLE}).\n\n"
                        "💡 <b>Tip:</b> Choose <b>⚖️ Balanced Quality (&lt; 50 MB)</b> or <b>🎵 MP3 Audio</b> instead.",
                        parse_mode="HTML",
                    )
                    return 0, True
                if not mtproto_uploader.has_premium_user():
                    delete_msg(chat_id, progress_msg_id)
                    send_msg(
                        chat_id,
                        f"⚠️ <b>Large File Delivery Notice ({fsize // (1024 * 1024)} MB)</b>\n\n"
                        f"Files exceeding 2 GB require a valid Telegram Premium user session (up to 4 GB).\n\n"
                        f"💡 Please configure <code>USER_SESSION_STRING</code> or contact {ADMIN_HANDLE}.",
                        parse_mode="HTML",
                    )
                    return 0, True

            if not mtproto_uploader.is_available():
                print(f"⚠️ MTProto unavailable for large file {file_path} ({fsize // (1024 * 1024)}MB)")
                delete_msg(chat_id, progress_msg_id)
                send_msg(
                    chat_id,
                    f"⚠️ <b>Large File Delivery Notice ({fsize // (1024 * 1024)} MB)</b>\n\n"
                    "Telegram's MTProto high-speed gateway is currently completing a brief cooldown.\n\n"
                    "💡 <b>Tip:</b> Choose <b>⚖️ Balanced Quality (&lt; 50 MB)</b> or <b>🎵 MP3 Audio</b> for immediate delivery right now!",
                    parse_mode="HTML",
                )
                return 0, True

            if is_audio:
                clean_name = clean_media_title(raw_title, default="Audio Track")
                ok = mtproto_uploader.send_audio_sync(
                    chat_id,
                    file_path,
                    caption=caption_text or "",
                    title=clean_name[:64],
                    performer="Eternal Automation",
                    progress_msg_id=progress_msg_id,
                    tg_edit_func=edit_msg,
                )
                if ok and fsize > 2000 * 1024 * 1024 and not getattr(mtproto_uploader, "_bot_username", None):
                    send_msg(
                        chat_id,
                        f"✅ <b>Delivered ({fsize // (1024 * 1024)} MB)</b> to your <b>Telegram Saved Messages</b>.",
                        parse_mode="HTML",
                    )
                return (1 if ok else 0), False

            ok = mtproto_uploader.send_video_sync(
                chat_id,
                file_path,
                caption=caption_text or "",
                duration=v_meta.get("duration"),
                width=v_meta.get("width"),
                height=v_meta.get("height"),
                thumb_path=thumb_file,
                progress_msg_id=progress_msg_id,
                tg_edit_func=edit_msg,
            )
            if ok and fsize > 2000 * 1024 * 1024 and not getattr(mtproto_uploader, "_bot_username", None):
                send_msg(
                    chat_id,
                    f"✅ <b>Delivered ({fsize // (1024 * 1024)} MB)</b> to your <b>Telegram Saved Messages</b>.",
                    parse_mode="HTML",
                )
            return (1 if ok else 0), False

        # Fast Standard Transfer (< 49 MB): HTTP Bot API
        with open(file_path, "rb") as f:
            if ext == ".gif":
                resp = tg(
                    "sendAnimation",
                    data=data_dict,
                    files={"animation": (os.path.basename(file_path), f, "image/gif")},
                    timeout=120,
                )
            elif ext in (".jpg", ".jpeg", ".png", ".webp"):
                mime = "image/png" if ext == ".png" else ("image/webp" if ext == ".webp" else "image/jpeg")
                resp = tg(
                    "sendPhoto",
                    data=data_dict,
                    files={"photo": (os.path.basename(file_path), f, mime)},
                    timeout=120,
                )
                if not resp.ok and "IMAGE_PROCESS_FAILED" in resp.text:
                    f.seek(0)
                    resp = tg(
                        "sendDocument",
                        data=data_dict,
                        files={"document": (os.path.basename(file_path), f, "application/octet-stream")},
                        timeout=120,
                    )
            elif is_audio:
                clean_name = clean_media_title(raw_title, default="Audio Track")
                true_ext = ext if ext in AUDIO_EXTENSIONS else ".m4a"
                audio_filename = format_clean_audio_filename(clean_name, ext=true_ext)
                data_dict["title"] = clean_name[:64]
                data_dict["performer"] = "Eternal Automation"
                resp = tg(
                    "sendAudio",
                    data=data_dict,
                    files={"audio": (audio_filename, f, _audio_mime_for_ext(true_ext))},
                    timeout=120,
                )
            else:
                clean_vname = format_clean_video_filename(raw_title, ext=ext)
                data_dict["supports_streaming"] = True
                if v_meta.get("duration"):
                    data_dict["duration"] = v_meta["duration"]
                if v_meta.get("width"):
                    data_dict["width"] = v_meta["width"]
                if v_meta.get("height"):
                    data_dict["height"] = v_meta["height"]
                files_payload = {"video": (clean_vname, f, "video/mp4")}
                thumb_fh = None
                if thumb_file and os.path.exists(thumb_file):
                    try:
                        thumb_fh = open(thumb_file, "rb")
                        files_payload["thumbnail"] = ("thumb.jpg", thumb_fh, "image/jpeg")
                    except Exception:
                        pass
                try:
                    resp = tg("sendVideo", data=data_dict, files=files_payload, timeout=120)
                finally:
                    if thumb_fh:
                        try:
                            thumb_fh.close()
                        except Exception:
                            pass

        if resp.ok:
            return 1, False
        print(f"⚠️ Failed to send media to {chat_id}: {resp.status_code} {resp.text}")
        return 0, False
    finally:
        if thumb_file and os.path.exists(thumb_file):
            try:
                os.remove(thumb_file)
            except Exception:
                pass


def deliver_media_items(
    media_items,
    chat_id,
    force_audio=False,
    progress_msg_id=None,
    job_id=None,
    default_title="Media",
    update_progress=None,
    has_standalone_text=False,
):
    """
    Delivers 1 or more local media items, automatically grouping eligible <49 MB
    photos/MP4 videos into Telegram media albums (chunks of up to 10 items) with
    flood-control pacing and clean batch labels. Returns (sent_count, large_notice_sent).
    """
    import time
    sent = 0
    notice_sent = False

    can_group = (
        len(media_items) > 1
        and not force_audio
        and all(
            os.path.splitext(f[0])[1].lower() in GROUPABLE_EXTENSIONS
            and not (len(f) > 2 and f[2])
            and (os.path.getsize(f[0]) < 49 * 1024 * 1024 if os.path.exists(f[0]) else True)
            for f in media_items
        )
    )

    if can_group:
        chunks = [media_items[i : i + 10] for i in range(0, len(media_items), 10)]
        total_chunks = len(chunks)
        total_items = len(media_items)
        for chunk_idx, chunk in enumerate(chunks):
            if job_id and is_job_cancelled(job_id):
                raise DownloadCancelledException("Download cancelled by user.")

            if total_chunks > 1:
                if update_progress:
                    try:
                        update_progress(f"📤 <b>Uploading Album (Batch {chunk_idx + 1}/{total_chunks} • {total_items} items)...</b>")
                    except Exception:
                        pass
                if chunk_idx > 0:
                    time.sleep(0.5)

            media_list = []
            files_dict = {}
            open_handles = []
            temp_thumbs = []

            try:
                for idx, item in enumerate(chunk):
                    fpath = item[0]
                    title = item[1] if len(item) > 1 and item[1] else default_title
                    ext = os.path.splitext(fpath)[1].lower()
                    mtype = "photo" if ext in (".jpg", ".jpeg", ".png") else "video"
                    attach_key = f"file_{idx}"
                    fh = open(fpath, "rb")
                    open_handles.append(fh)

                    mime_type = "image/png" if ext == ".png" else ("image/jpeg" if mtype == "photo" else "video/mp4")
                    clean_fname = format_clean_video_filename(title, ext=ext) if mtype == "video" else os.path.basename(fpath)
                    files_dict[attach_key] = (clean_fname, fh, mime_type)

                    item_obj = {"type": mtype, "media": f"attach://{attach_key}"}
                    if mtype == "video":
                        item_obj["supports_streaming"] = True
                        v_meta = get_video_metadata(fpath)
                        if v_meta.get("duration"):
                            item_obj["duration"] = v_meta["duration"]
                        if v_meta.get("width"):
                            item_obj["width"] = v_meta["width"]
                        if v_meta.get("height"):
                            item_obj["height"] = v_meta["height"]
                        t_path = generate_video_thumbnail(fpath)
                        if t_path and os.path.exists(t_path):
                            t_key = f"thumb_{idx}"
                            t_fh = open(t_path, "rb")
                            open_handles.append(t_fh)
                            temp_thumbs.append(t_path)
                            files_dict[t_key] = ("thumb.jpg", t_fh, "image/jpeg")
                            item_obj["thumbnail"] = f"attach://{t_key}"

                    if idx == 0:
                        if chunk_idx == 0:
                            cap = format_caption(title, fpath)
                        elif total_chunks > 1:
                            start_n = chunk_idx * 10 + 1
                            end_n = start_n + len(chunk) - 1
                            cap = f"📸 <b>Album Part {chunk_idx + 1}/{total_chunks} ({start_n}–{end_n} of {total_items})</b>"
                        else:
                            cap = None
                        if cap:
                            item_obj["caption"] = cap
                            item_obj["parse_mode"] = "HTML"
                    media_list.append(item_obj)

                if media_list:
                    resp = tg(
                        "sendMediaGroup",
                        data={"chat_id": chat_id, "media": json.dumps(media_list)},
                        files=files_dict,
                        timeout=120,
                    )
                    if resp.ok:
                        sent += len(media_list)
                    else:
                        print(f"⚠️ sendMediaGroup failed ({resp.status_code} {resp.text}). Retrying without caption...")
                        for m_obj in media_list:
                            m_obj.pop("caption", None)
                            m_obj.pop("parse_mode", None)
                        for fh in open_handles:
                            try:
                                fh.seek(0)
                            except Exception:
                                pass

                        resp2 = tg(
                            "sendMediaGroup",
                            data={"chat_id": chat_id, "media": json.dumps(media_list)},
                            files=files_dict,
                            timeout=120,
                        )
                        if resp2.ok:
                            sent += len(media_list)
                        else:
                            print(f"⚠️ sendMediaGroup retry failed ({resp2.status_code} {resp2.text}). Falling back to individual delivery...")
                            for fh in open_handles:
                                try:
                                    fh.close()
                                except Exception:
                                    pass
                            open_handles.clear()
                            for item in chunk:
                                s_cnt, n_sent = deliver_single_media_item(
                                    item,
                                    chat_id,
                                    force_audio=force_audio,
                                    progress_msg_id=progress_msg_id,
                                    job_id=job_id,
                                    default_title=default_title,
                                )
                                sent += s_cnt
                                notice_sent = notice_sent or n_sent
            finally:
                for fh in open_handles:
                    try:
                        fh.close()
                    except Exception:
                        pass
                for t_path in temp_thumbs:
                    try:
                        if os.path.exists(t_path):
                            os.remove(t_path)
                    except Exception:
                        pass
    else:
        for item in media_items:
            s_cnt, n_sent = deliver_single_media_item(
                item,
                chat_id,
                force_audio=force_audio,
                progress_msg_id=progress_msg_id,
                job_id=job_id,
                default_title=default_title,
            )
            sent += s_cnt
            notice_sent = notice_sent or n_sent

    return sent, notice_sent
