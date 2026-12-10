# -*- coding: utf-8 -*-
"""對話圖片的重新編碼(T56;`docs/plans/對話傳圖片計畫書.md` §2.2;憲法 A.3 v1.23 對話圖片條)。

用途: 把使用者上傳的位元組變成**伺服器自己產生的**圖片:驗格式 → 轉正方向 → 縮圖 → 重新編碼、丟掉中繼資料。
副作用: 無(純函式;不碰資料庫、不寫 log —— log 由呼叫端寫,只記代碼)。

🔴 為什麼一定要重新編碼,而不是驗過格式就原樣存:
   ① 照片的 EXIF 常帶 **GPS 定位**、相機序號、拍攝時間 —— 傳給同事的是畫面,不是家裡的座標;
   ② 「看起來是 JPEG」的檔案可以同時是合法的 HTML / ZIP(polyglot)。原樣回給瀏覽器,
      在同源之下就是 stored XSS(本系統第一風險,A.3)。重新編碼後的位元組全部由 Pillow 寫出,裡面沒有上傳者的任何一段原文。
🔴 原始位元組與原始檔名**不離開這支函式**:回傳值只有重新編碼後的結果。
"""
from __future__ import annotations

import io
import warnings
from dataclasses import dataclass

from PIL import Image, ImageOps, UnidentifiedImageError

from app.validation import BadRequest

MAX_UPLOAD_BYTES = 10 * 1024 * 1024     # 上傳上限 10 MB(計畫書 §8 ②)
MAX_PIXELS = 40_000_000                 # 寬 × 高上限:擋解壓縮炸彈(小檔、超大畫面)
MAX_SIDE = 2048                         # 長邊縮到 2048px(計畫書 §8 ②)
JPEG_QUALITY = 85
# 🔴 白名單看的是 Pillow 從**檔頭**認出來的格式,不看副檔名、不看瀏覽器送來的 Content-Type。
#    GIF 不收:動畫只能留第一格,使用者會以為傳的是動畫;SVG Pillow 本來就認不出來(它是 XML,可以帶腳本)。
ALLOWED_FORMATS = frozenset({"JPEG", "PNG", "WEBP"})


class ImageRejected(BadRequest):
    """圖片不收 → 400。`code` 是 `bad_image` 或 `image_too_large`。

    ⚠ 訊息只有一句固定的話,**不帶 Pillow 的例外文字**:那些文字可能含檔頭內容或路徑。
    """

    def __init__(self, code: str) -> None:
        detail = "圖片太大(上限 10 MB、4000 萬像素)" if code == "image_too_large" else "圖片格式不支援或已損壞"
        super().__init__(code, detail)


@dataclass(frozen=True)
class Processed:
    """重新編碼後的圖片。`data` 是要存進 `message_image.data` 的位元組。"""

    content_type: str
    data: bytes
    width: int
    height: int


def _has_alpha(img: Image.Image) -> bool:
    """有沒有真的透明度(調色盤圖的 transparency 也算)。"""
    return img.mode in ("RGBA", "LA", "PA") or (img.mode == "P" and "transparency" in img.info)


def reencode(raw: bytes) -> Processed:
    """驗證並重新編碼一張上傳的圖片。

    參數: raw — 上傳的原始位元組(呼叫端最多讀 MAX_UPLOAD_BYTES + 1)
    回傳: Processed(JPEG,或有透明度時 PNG)
    錯誤: ImageRejected(400)—— `image_too_large`(> 10 MB 或 > 40 MP)/ `bad_image`(其他一切)
    """
    # ① 大小:先擋,不讓 Pillow 碰超大的輸入
    if len(raw) > MAX_UPLOAD_BYTES:
        raise ImageRejected("image_too_large")
    try:
        # ② 開檔只讀檔頭(Pillow 是 lazy 的):這時還沒有解碼任何像素
        with warnings.catch_warnings():
            # 🔴 Pillow 超過 Image.MAX_IMAGE_PIXELS 只發 DecompressionBombWarning(到兩倍才拋例外)。
            #    我們自己在 ③ 用 MAX_PIXELS 擋;這裡把警告升成錯誤,不讓它只留在 stderr。
            warnings.simplefilter("error", Image.DecompressionBombWarning)
            img = Image.open(io.BytesIO(raw))
            if img.format not in ALLOWED_FORMATS:
                raise ImageRejected("bad_image")
            # ③ 像素數:在解碼**之前**擋(炸彈的檔案很小,畫面很大)
            if img.width * img.height > MAX_PIXELS:
                raise ImageRejected("image_too_large")
            # ④ 完整解碼 —— 壞檔、截斷的檔在這一步失敗
            img.load()
    except ImageRejected:
        raise
    except Image.DecompressionBombError:
        raise ImageRejected("image_too_large") from None
    except Image.DecompressionBombWarning:
        raise ImageRejected("image_too_large") from None
    except (UnidentifiedImageError, OSError, ValueError, SyntaxError, EOFError):
        # SyntaxError / EOFError:Pillow 的部分解碼器對壞檔拋這兩種(不是我們的程式有語法錯)
        raise ImageRejected("bad_image") from None

    icc = img.info.get("icc_profile")          # 色彩描述檔:計畫書 §2.2 唯一保留的中繼資料
    # ⑤ 依 EXIF 轉正方向(之後 EXIF 就不需要了,也不會寫回去)
    img = ImageOps.exif_transpose(img)
    # ⑥ 縮圖:長邊 ≤ 2048(thumbnail 只縮不放大、保持比例)
    img.thumbnail((MAX_SIDE, MAX_SIDE), Image.Resampling.LANCZOS)

    # ⑦ 重新編碼。🔴 不傳 exif=;PNG 不傳 pnginfo —— 原圖的文字區塊、EXIF、XMP 都不會寫出去
    buf = io.BytesIO()
    extra = {"icc_profile": icc} if icc else {}
    if _has_alpha(img):
        img.convert("RGBA").save(buf, "PNG", optimize=True, **extra)
        ctype = "image/png"
    else:
        img.convert("RGB").save(buf, "JPEG", quality=JPEG_QUALITY, optimize=True, **extra)
        ctype = "image/jpeg"
    return Processed(content_type=ctype, data=buf.getvalue(), width=img.width, height=img.height)


# ═══════════════════════════════════════════════════════════════════════
# T57:回應(計畫書 §2.5)—— 參與者與管理員兩支端點共用
# ═══════════════════════════════════════════════════════════════════════
IMAGE_CACHE_CONTROL = "private, max-age=86400, immutable"


def image_response(img):
    """把一張存好的圖片包成 HTTP 回應。

    參數: img — `MessageImage`(呼叫方已做完權限判定)
    回傳: fastapi `Response`
    🔴 `Content-Type` 取**存下來的**格式(重新編碼後只會是 jpeg / png),不是上傳者說的;
       加 `nosniff`,瀏覽器不得自己猜成別的型別。
    🔴 `Cache-Control` 是 T23「動態回應一律 no-store」的**例外,只限這兩支**:對話區每 5 秒重新載入(T38),
       不快取就每 5 秒重抓每一張圖。`private` 不讓中間快取留;id 不重用、內容不會變,所以 `immutable`。
       `app/main.py` 的 middleware 只在路由**沒設**時補 no-store,所以這裡設了就保留。
    """
    from fastapi import Response

    return Response(content=bytes(img.data), media_type=img.content_type, headers={
        "X-Content-Type-Options": "nosniff",
        "Content-Disposition": "inline",
        "Cache-Control": IMAGE_CACHE_CONTROL,
    })
