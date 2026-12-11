/* T54:對話輸入框按 Enter 送出、Shift+Enter 換行(Q-20261209-1635-2 選 A)。
 *
 * 站內信的第一支 JavaScript。只管帶 `data-enter-send` 的 <textarea>,其餘什麼都不碰。
 * T58 加兩件:①選了圖片 → 把檔名寫進同一個 label 裡的 .reply-image-name(只用 textContent,不當 HTML 解讀:
 *   檔名是使用者電腦上的字串,照樣當純文字);②只有圖、沒有字也可以按 Enter 送出。
 * 🔴 由 CSP `script-src 'nonce-…'` 放行(不是 'self':同一個 hostname 上還有別的 App)。
 * 🔴 不連網、不改 DOM 內容、不讀 cookie:只決定「這一下 Enter 要不要送出表單」。
 * 沒有這支腳本(被擋、舊瀏覽器)時一切照舊:Enter 換行、按「送出」鈕寄出。
 */
(function () {
  "use strict";
  document.addEventListener("keydown", function (e) {
    var t = e.target;
    if (!t || t.tagName !== "TEXTAREA" || !t.hasAttribute("data-enter-send")) return;
    if (e.key !== "Enter") return;
    // Shift+Enter = 換行;Ctrl / Alt / Cmd 組合鍵留給瀏覽器與輸入法
    if (e.shiftKey || e.ctrlKey || e.altKey || e.metaKey) return;
    // 🔴 中文輸入法選字中的 Enter 是「確認選字」,不是送出(keyCode 229 = 舊版 Chromium / Safari 的選字中)
    if (e.isComposing || e.keyCode === 229) return;
    e.preventDefault();
    var form = t.form;
    // 只有空白:不送、也不換行 —— 除非已經選了一張圖(T58:只傳圖是合法的一則)
    var file = form && form.querySelector('input[type="file"]');
    var hasFile = !!(file && file.files && file.files.length);
    if (!form || (!t.value.trim() && !hasFile)) return;
    if (form.getAttribute("data-sending") === "1") return;   // 連按 Enter 不重複寄
    if (typeof form.requestSubmit === "function") {
      // requestSubmit 走瀏覽器的 required / maxlength 驗證;驗證不過就不會真的送出
      if (!form.checkValidity()) { form.reportValidity(); return; }
      form.setAttribute("data-sending", "1");
      form.requestSubmit();
    } else {
      form.setAttribute("data-sending", "1");
      form.submit();
    }
  });

  // T58:顯示選了哪個檔(取消選擇 → 清空)
  document.addEventListener("change", function (e) {
    var input = e.target;
    if (!input || input.type !== "file") return;
    var label = input.closest(".reply-image");
    var out = label && label.querySelector(".reply-image-name");
    if (!out) return;
    out.textContent = (input.files && input.files.length) ? input.files[0].name : "";
  });
})();
