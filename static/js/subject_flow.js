/* استلام ثم إجراء من سطر الجدول، وملخص الأحداث عند المرور أو اللمس. */
(function () {
  var csrf = function () { var m = document.querySelector('meta[name="csrf-token"]'); return m ? m.content : ""; };
  var esc = function (s) { return String(s == null ? "" : s).replace(/[&<>"]/g, function (c) { return { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[c]; }); };
  var post = function (url, fd) { return fetch(url, { method: "POST", body: fd, credentials: "same-origin", headers: { "X-CSRFToken": csrf() } }).then(function (r) { return r.json().catch(function () { return { ok: false, error: r.status >= 500 ? "الخادم لم يرد بشكل صحيح (" + r.status + ")، حاول مرة أخرى" : "تعذّر التنفيذ (" + r.status + ")، حدّث الصفحة وحاول مرة أخرى" }; }); }).catch(function () { return { ok: false, error: "تعذّر الاتصال بالخادم، حاول مرة أخرى بعد قليل" }; }); };
  // يعطّل الزر أثناء الإرسال ويُظهر «جارٍ التنفيذ…» ثم يعيده عند الفشل (حتى لا يبدو أن الضغط لم يعمل)
  var busy = function (btn, pr) { if (!btn) return pr; var t = btn.textContent; btn.disabled = true; btn.textContent = "جارٍ التنفيذ…"; return pr.then(function (j) { if (!j.ok) { btn.disabled = false; btn.textContent = t; } return j; }); };
  var rowOf = function (id) { return document.querySelector('[data-subject-row][data-od-id="' + id + '"]'); };
  // نحفظ التبويب ومكان التمرير بنفس آلية odoo.js (od-keep) قبل إعادة التحميل حتى لا يعود المستخدم لأعلى الصفحة.
  var back = function () {
    try { var cur = document.querySelector(".od-on"); sessionStorage.setItem("od-keep:" + location.pathname, JSON.stringify({ t: Date.now(), p: cur && cur.id, y: Math.round(window.scrollY), c: 0 })); } catch (e) {}
    location.reload();
  };

  function receive(id) {
    var row = rowOf(id); if (!row) return;
    var fd = new FormData(); fd.append("action", "acknowledge"); 
    fetch(row.dataset.odRespond, { method: "POST", body: fd, credentials: "same-origin", headers: { "X-CSRFToken": csrf() }, redirect: "follow" })
      .then(function () {
        // الاستلام يحوّل الموضوع من «جديد» إلى «قيد التنفيذ»: لا نُبقي فلتر حالة قديماً يُخفيه بعد إعادة التحميل.
        var u = new URL(location.href); if (u.searchParams.has("status")) { u.searchParams.delete("status"); location.href = u.toString(); } else back(id);
      });
  }

  function action(id) {
    fetch("/subjects/" + id + "/action-options/", { credentials: "same-origin" }).then(function (r) { if (!r.ok) throw new Error("http " + r.status); return r.json(); }).then(function (o) {
      if (o.sus_mode) susDlg(id, o); else if (o.mode === "chain") chainDlg(id, o); else actionFull(id, o);
    }).catch(function () { if (window.toast) window.toast("تعذّر تحميل خيارات الإجراء، حاول مرة أخرى", "error"); });
  }

  function susDlg(id, o) {
    var row = rowOf(id); var title = row ? row.dataset.odTitle : "";
    var i = o.sus[0] || {};
    var d = document.createElement("dialog"); d.className = "af-dlg";
    d.innerHTML = '<h3>موضوع معلّق: ' + esc(title) + '</h3>' +
      '<p class="muted">المطلوب: <b>' + esc(i.item) + '</b> · من: ' + esc(i.from) + (i.follow_up ? ' · المتابعة: ' + esc(i.follow_up) : '') + '<br>صاحب الخطوة: ' + esc(i.holder) + '</p>' +
      (o.can_cancel ? '<label class="af-f">ملاحظات (اختياري)<textarea rows="3" data-su-notes placeholder="اكتب هنا…"></textarea></label>' : '<p class="muted">يمكن لصاحب الخطوة أو المشرف أو المدير العام إلغاء التعليق.</p>') +
      '<div class="af-err" data-su-err></div><div class="af-row"><button type="button" class="btn" data-af-close>إغلاق</button>' +
      (o.can_takeover ? '<button type="button" class="btn" data-su-take title="اكتب السبب في الملاحظات">أتولّى الموضوع</button>' : '') +
      (o.can_cancel ? '<button type="button" class="btn primary" data-su-cancel>إلغاء التعليق</button>' : '') + '</div>';
    document.body.appendChild(d); d.showModal(); d.addEventListener("close", function () { d.remove(); });
    var _sn = d.querySelector("[data-su-notes]"); if (_sn) _sn.focus();
    function run(btn, mode, msg) {
      var notes = d.querySelector("[data-su-notes]"), err = d.querySelector("[data-su-err]");
      notes = notes ? notes.value.trim() : "";
      if (mode === "takeover" && !notes) { err.textContent = "اكتب سبب التولّي في الملاحظات."; return; }
      err.textContent = "";
      var fd = new FormData(); fd.append("mode", mode); fd.append("notes", notes);
      busy(btn, post("/subjects/" + id + "/action/", fd)).then(function (j) {
        if (!j.ok) { err.textContent = j.error || "تعذّر التنفيذ"; return; }
        d.close();
        if (window.__slRefresh) window.__slRefresh().then(function () { if (window.toast) window.toast(msg, "success"); }).catch(back);
        else back();
      });
    }
    d.addEventListener("click", function (ev) {
      if (ev.target.closest("[data-af-close]")) d.close();
      var c = ev.target.closest("[data-su-cancel]"); if (c) run(c, "unsuspend", "تم إلغاء التعليق");
      var t = ev.target.closest("[data-su-take]"); if (t) run(t, "takeover", "تم تولّي الموضوع");
    });
  }

  // لافتة التعليق داخل نافذة الإجراء العادية: معلومات + زر «إلغاء التعليق»، مع بقاء بقية الخيارات (مساهمة/تولٍّ/تنفيذ)
  function susBanner(d, id, o) {
    if (!(o.sus && o.sus.length && o.can_cancel)) return;
    var i = o.sus[0], b = document.createElement("div"); b.className = "af-sus";
    b.innerHTML = '<p class="muted">معلّق لاستيفاء: <b>' + esc(i.item) + '</b> · من: ' + esc(i.from) + ' · صاحب الخطوة: ' + esc(i.holder) + '</p><div class="af-err" data-sb-err></div><button type="button" class="btn sm" data-sb-cancel>إلغاء التعليق</button>';
    var h = d.querySelector("h3"); h.parentNode.insertBefore(b, h.nextSibling);
    b.querySelector("[data-sb-cancel]").addEventListener("click", function (ev) {
      var fd = new FormData(); fd.append("mode", "unsuspend");
      busy(ev.currentTarget, post("/subjects/" + id + "/action/", fd)).then(function (j) {
        if (!j.ok) { b.querySelector("[data-sb-err]").textContent = j.error || "تعذّر التنفيذ"; return; }
        d.close();
        if (window.__slRefresh) window.__slRefresh().then(function () { if (window.toast) window.toast("تم إلغاء التعليق", "success"); }).catch(back); else back();
      });
    });
  }

  function chainDlg(id, o) {
    var row = rowOf(id); var title = row ? row.dataset.odTitle : "";
    var d = document.createElement("dialog"); d.className = "af-dlg";
    d.innerHTML = '<h3>إجراء على: ' + esc(title) + '</h3>' +
      '<div class="af-types"><label class="af-type on" data-ch-o="contribute"><input type="radio" name="ch" checked><i>＋</i> أضيف معلومة أو ملاحظة</label>' +
      (o.can_takeover ? '<label class="af-type" data-ch-o="takeover"><input type="radio" name="ch"><i>↪</i> أتولّى الموضوع بدلاً من ' + esc(o.holder) + ' (لغيابه)</label>' : '') + '</div>' +
      '<p class="muted" data-ch-hint>تُسجَّل مساهمتك في ملخص الإجراءات دون تغيير حالة الموضوع أو صاحب العهدة.</p>' +
      '<label class="af-f"><span data-ch-lbl>المعلومة / الملاحظة</span><textarea rows="4" data-ch-notes placeholder="اكتب هنا…"></textarea></label>' +
      '<label class="af-f" data-ch-fw>مرفقات (اختياري)<input type="file" multiple data-ch-files></label>' +
      '<div class="af-err" data-ch-err></div><div class="af-row"><button type="button" class="btn" data-af-close>إلغاء</button><button type="button" class="btn primary" data-ch-go>تسجيل</button></div>';
    document.body.appendChild(d); d.showModal(); d.addEventListener("close", function () { d.remove(); });
    susBanner(d, id, o);
    var mode = "contribute";
    d.addEventListener("click", function (ev) {
      var m = ev.target.closest("[data-ch-o]");
      if (m) {
        mode = m.dataset.chO; d.querySelectorAll("[data-ch-o]").forEach(function (x) { x.classList.toggle("on", x === m); }); m.querySelector("input").checked = true;
        d.querySelector("[data-ch-lbl]").textContent = mode === "takeover" ? "سبب التولّي (إجباري)" : "المعلومة / الملاحظة";
        d.querySelector("[data-ch-hint]").textContent = mode === "takeover" ? "يصبح الموضوع في عهدتك ثم يمكنك التنفيذ أو التوجيه." : "تُسجَّل مساهمتك في ملخص الإجراءات دون تغيير حالة الموضوع أو صاحب العهدة.";
        d.querySelector("[data-ch-fw]").hidden = mode === "takeover";
      }
      if (ev.target.closest("[data-af-close]")) d.close();
      if (ev.target.closest("[data-ch-go]")) {
        var notes = d.querySelector("[data-ch-notes]").value.trim(), err = d.querySelector("[data-ch-err]");
        var fd = new FormData(); fd.append("mode", mode); fd.append("notes", notes);
        if (mode === "contribute") Array.prototype.forEach.call(d.querySelector("[data-ch-files]").files, function (f) { fd.append("files", f); });
        else if (!notes) { err.textContent = "اكتب السبب."; return; }
        busy(ev.target.closest("[data-ch-go]"), post("/subjects/" + id + "/action/", fd)).then(function (j) { if (j.ok) back(); else err.textContent = j.error || "تعذّر التنفيذ"; });
      }
    });
  }

  document.addEventListener("click", function (e) {
    var ib = e.target.closest("[data-af-seen]"); if (!ib) return;
    e.stopPropagation();
    var fd = new FormData(); fd.append("mode", "info_ack");
    busy(ib, post("/subjects/" + ib.dataset.afId + "/action/", fd)).then(function (j) {
      if (!j.ok) { if (window.toast) window.toast(j.error || "تعذّر تسجيل الاطلاع", "error"); return; }
      if (window.__slRefresh) window.__slRefresh().then(function () { if (window.toast) window.toast("تم تسجيل اطلاعك", "success"); }).catch(function () { back(); }); else back();
    });
  }, true);

  function actionFull(id, o) {
    var row = rowOf(id); if (!row) return;
    var d = document.createElement("dialog"); d.className = "af-dlg";
    d.innerHTML = '<h3>إجراء على: ' + esc(row.dataset.odTitle) + '</h3>' +
      '<div class="af-types" data-af-types><label class="af-type" data-af-o="route"><input type="radio" name="af"><i>↪</i> أوجّهه لشخص</label><label class="af-type" data-af-o="do"><input type="radio" name="af"><i>✓</i> أنفّذه بنفسي</label><label class="af-type" data-af-o="part" hidden><input type="radio" name="af"><i>＋</i> أضيف مشاركاً</label><label class="af-type" data-af-o="info" hidden><input type="radio" name="af"><i>👁</i> للاطلاع فقط</label><label class="af-type" data-af-o="sus" hidden><input type="radio" name="af"><i>⏸</i> أحتاج مستندات</label><label class="af-type" data-af-o="cls" hidden><input type="radio" name="af"><i>■</i> أغلق الموضوع</label><label class="af-type" data-af-o="rqc" hidden><input type="radio" name="af"><i>■</i> أطلب الإغلاق</label><label class="af-type" data-af-o="ret" hidden><input type="radio" name="af"><i>↩</i> ليس من اختصاصي</label></div>' +
      '<div class="muted af-why" data-af-why hidden></div><p class="af-q" data-af-q></p>' +
      '<div data-af-ret hidden><label class="af-f">سبب الرفض / الإرجاع (إجباري)<textarea rows="3" data-af-rnotes placeholder="اكتب هنا…"></textarea></label>' +
      '<div class="af-err" data-af-rerr></div><div class="af-row"><button type="button" class="btn" data-af-close>إلغاء</button><button type="button" class="btn primary" data-af-retdone>إرجاع للمحيل</button></div></div>' +
      '<div data-af-info hidden><div class="af-f">يُرسَل للاطلاع والعلم دون تكليف<div class="af-ppl" data-in-list></div></div>' +
      '<label class="af-f">ملاحظة (اختياري)<textarea rows="2" data-in-notes placeholder="اكتب هنا…"></textarea></label>' +
      '<div class="af-err" data-in-err></div><div class="af-row"><button type="button" class="btn" data-af-close>إلغاء</button><button type="button" class="btn primary" data-in-go>إرسال للاطلاع</button></div></div>' +
      '<div data-af-sus hidden><label class="af-f">المستند أو الإجراء المطلوب<input type="text" data-su-item placeholder="اكتب هنا…"></label>' +
      '<label class="af-f">مطلوب من<select data-su-from></select></label>' +
      '<label class="af-f">تاريخ المتابعة (اختياري)<input type="date" data-su-date></label>' +
      '<p class="muted">تُعلَّق خطوتك فقط؛ يصل إشعار للمطلوب منه على الشاشة، وعند إلغاء التعليق تعود الخطوة بحالتها السابقة.</p>' +
      '<div class="af-err" data-su-err2></div><div class="af-row"><button type="button" class="btn" data-af-close>إلغاء</button><button type="button" class="btn primary" data-su-done>تعليق الخطوة</button></div></div>' +
      '<div data-af-cls hidden><label class="af-f" data-cl-ow>نتيجة الإغلاق (إجباري)<input type="text" data-cl-outcome placeholder="اكتب هنا…"></label>' +
      '<label class="af-f">ملاحظات<textarea rows="3" data-cl-notes placeholder="اكتب هنا…"></textarea></label>' +
      '<p class="muted" data-cl-hint></p><div class="af-err" data-cl-err></div><div class="af-row"><button type="button" class="btn" data-af-close>إلغاء</button><button type="button" class="btn primary" data-cl-go>تأكيد</button></div></div>' +
      '<div data-af-route><p class="muted">جاري التحميل…</p></div>' +
      '<div data-af-do hidden><label class="af-f">ماذا نفّذت؟<select data-af-choice></select></label>' +
      '<label class="af-f">ملاحظات التنفيذ<textarea rows="3" data-af-notes placeholder="اكتب هنا…"></textarea></label>' +
      '<label class="af-f">مرفقات (اختياري)<input type="file" multiple data-af-files></label>' +
      '<div class="af-err" data-af-err></div><div class="af-row"><button type="button" class="btn" data-af-close>إلغاء</button><button type="button" class="btn primary" data-af-done>تأكيد التنفيذ</button></div></div>';
    document.body.appendChild(d); d.showModal();
    d.addEventListener("close", function () { d.remove(); });
    Promise.resolve(o).then(function (oo) { susBanner(d, id, oo); });
    var routeMode = "route", clsMode = "cls";
    var Q = { cls: "سيُغلق الموضوع ويُؤرشف.", rqc: "يصل الطلب لمشرفك وهو من يغلق." };
    var rb = d.querySelector("[data-af-route]"), db = d.querySelector("[data-af-do]"), sel = d.querySelector("[data-af-choice]");
    Promise.resolve(o).then(function (o) {
      sel.innerHTML = o.choices.map(function (c) { return '<option value="' + c.id + '">' + esc(c.name) + '</option>'; }).join("");
      if (o.can_return) d.querySelector('[data-af-o="ret"]').hidden = false;
      if (o.can_participant) d.querySelector('[data-af-o="part"]').hidden = false;
      if (o.can_info) {
        d.querySelector('[data-af-o="info"]').hidden = false;
        d.querySelector("[data-in-list]").innerHTML = (o.info_targets || o.targets).map(function (p) { return '<label class="af-chk"><input type="checkbox" value="' + p.id + '"> ' + esc(p.name) + '</label>'; }).join("");
      }
      if (o.can_close_now) d.querySelector('[data-af-o="cls"]').hidden = false;
      if (o.can_req_close) d.querySelector('[data-af-o="rqc"]').hidden = false;
      if (o.can_suspend) {
        d.querySelector('[data-af-o="sus"]').hidden = false;
        d.querySelector("[data-su-from]").innerHTML = '<option value="">اختر…</option><optgroup label="أشخاص">' + o.people.map(function (p) { return '<option value="p:' + p.id + '">' + esc(p.name) + '</option>'; }).join("") + '</optgroup><optgroup label="وحدات">' + o.units.map(function (u) { return '<option value="u:' + u.id + '">' + esc(u.name) + '</option>'; }).join("") + '</optgroup>';
      }
    });
    fetch(row.dataset.odRefer + "?partial=1", { credentials: "same-origin" }).then(function (r) { return r.text(); }).then(function (html) {
      rb.innerHTML = html;
      if (!rb.querySelector(".rf-opt")) {
        var ro = d.querySelector('[data-af-o="route"]'); ro.hidden = true;
        var why = d.querySelector("[data-af-why]"); why.hidden = false; why.textContent = "التوجيه لشخص غير متاح لأنه لا يوجد مستلمون متاحون لك.";
        d.querySelector('[data-af-o="do"]').click();
        return;
      }
      rb.querySelectorAll("script").forEach(function (s) { var n = document.createElement("script"); n.textContent = s.textContent; s.replaceWith(n); });
      var form = rb.querySelector("form");
      if (form) form.addEventListener("submit", function (ev) {
        ev.preventDefault(); ev.stopImmediatePropagation();
        var fd = new FormData(form); fd.set("mode", routeMode);
        post("/subjects/" + id + "/action/", fd).then(function (j) { if (j.ok) back(); else showErr(rb, j.error); });
      }, true);
      var c = rb.querySelector("[data-rf-cancel]"); if (c) c.addEventListener("click", function (ev) { ev.preventDefault(); d.close(); });
      d.querySelector('[data-af-o="route"]').click();
    });
    function showErr(scope, msg) {
      var e = scope.querySelector(".af-err"); if (!e) { e = document.createElement("div"); e.className = "af-err"; scope.appendChild(e); }
      e.textContent = msg || "تعذّر التنفيذ";
    }
    d.addEventListener("click", function (ev) {
      var o = ev.target.closest("[data-af-o]");
      if (o) { var doit = o.dataset.afO === "do"; d.querySelectorAll("[data-af-o]").forEach(function (x) { x.classList.toggle("on", x === o); }); o.querySelector("input").checked = true; var k = o.dataset.afO; routeMode = k === "part" ? "addpart" : "route"; rb.hidden = k !== "route" && k !== "part"; db.hidden = k !== "do"; d.querySelector("[data-af-ret]").hidden = k !== "ret"; d.querySelector("[data-af-sus]").hidden = k !== "sus"; d.querySelector("[data-af-info]").hidden = k !== "info"; d.querySelector("[data-af-cls]").hidden = k !== "cls" && k !== "rqc"; d.querySelector("[data-cl-ow]").hidden = k === "rqc"; d.querySelector("[data-cl-hint]").textContent = k === "rqc" ? "يصل طلب الإغلاق لمشرفك وهو الذي يغلق الموضوع." : "يُغلق الموضوع ويُؤرشف ويصل إشعار لمن في السلسلة. لا يُغلق إن بقيت خطوة مفتوحة لدى غيرك أو تعليق قائم."; clsMode = k; d.querySelector("[data-af-q]").textContent = Q[k] || ""; }
      if (ev.target.closest("[data-af-close]")) d.close();
      if (ev.target.closest("[data-cl-go]")) {
        var cf = new FormData(); cf.append("mode", clsMode === "rqc" ? "request_close" : "close"); cf.append("notes", d.querySelector("[data-cl-notes]").value); cf.append("outcome", d.querySelector("[data-cl-outcome]").value);
        busy(ev.target.closest("[data-cl-go]"), post("/subjects/" + id + "/action/", cf)).then(function (j) { if (j.ok) back(); else d.querySelector("[data-cl-err]").textContent = j.error || "تعذّر التنفيذ"; });
      }
      if (ev.target.closest("[data-in-go]")) {
        var inf = new FormData(); inf.append("mode", "for_info"); inf.append("notes", d.querySelector("[data-in-notes]").value);
        var picked = d.querySelectorAll("[data-in-list] input:checked");
        if (!picked.length) { d.querySelector("[data-in-err]").textContent = "اختر من يُرسَل إليه."; return; }
        Array.prototype.forEach.call(picked, function (c) { inf.append("target_user_ids", c.value); });
        busy(ev.target.closest("[data-in-go]"), post("/subjects/" + id + "/action/", inf)).then(function (j) {
          if (!j.ok) { d.querySelector("[data-in-err]").textContent = j.error || "تعذّر الإرسال"; return; }
          d.close(); if (window.__slRefresh) window.__slRefresh().then(function () { if (window.toast) window.toast("أُرسل للاطلاع", "success"); }).catch(back); else back();
        });
      }
      if (ev.target.closest("[data-su-done]")) {
        var sf = new FormData(); sf.append("mode", "suspend"); sf.append("item", d.querySelector("[data-su-item]").value); sf.append("from", d.querySelector("[data-su-from]").value); sf.append("follow_up", d.querySelector("[data-su-date]").value);
        busy(ev.target.closest("[data-su-done]"), post("/subjects/" + id + "/action/", sf)).then(function (j) { if (j.ok) back(); else d.querySelector("[data-su-err2]").textContent = j.error || "تعذّر التعليق"; });
      }
      if (ev.target.closest("[data-af-retdone]")) {
        var rn = d.querySelector("[data-af-rnotes]").value.trim();
        if (!rn) { d.querySelector("[data-af-rerr]").textContent = "اكتب سبب الإرجاع."; return; }
        var rf = new FormData(); rf.append("mode", "return"); rf.append("notes", rn);
        post("/subjects/" + id + "/action/", rf).then(function (j) { if (j.ok) back(); else d.querySelector("[data-af-rerr]").textContent = j.error || "تعذّر الإرجاع"; });
      }
      if (ev.target.closest("[data-af-done]")) {
        var fd = new FormData(); fd.append("choice_id", sel.value); fd.append("notes", d.querySelector("[data-af-notes]").value);
        Array.prototype.forEach.call(d.querySelector("[data-af-files]").files, function (f) { fd.append("files", f); });
        post("/subjects/" + id + "/action/", fd).then(function (j) { if (j.ok) back(); else showErr(db, j.error); });
      }
    });
  }

  function manage(id) {
    var row = rowOf(id); var title = row ? row.dataset.odTitle : "";
    var d = document.createElement("dialog"); d.className = "af-dlg";
    d.innerHTML = '<h3>سحب / استبدال الإحالة: ' + esc(title) + '</h3><div data-mg-body><p class="muted">جاري التحميل…</p></div>';
    document.body.appendChild(d); d.showModal(); d.addEventListener("close", function () { d.remove(); });
    fetch("/subjects/" + id + "/referrals-manage/", { credentials: "same-origin" }).then(function (r) { return r.json(); }).then(function (o) {
      var b = d.querySelector("[data-mg-body]");
      if (!o.items.length) { b.innerHTML = '<p class="muted">لا توجد إحالات يمكن سحبها أو استبدالها.</p><div class="af-row"><button type="button" class="btn" data-af-close>إغلاق</button></div>'; return; }
      b.innerHTML = '<label class="af-f">الإحالة / المستلم<select data-mg-item>' + o.items.map(function (i) { return '<option value="' + i.recipient_id + '" data-ref="' + i.referral_id + '">' + esc(i.name) + ' (' + esc(i.status) + ')</option>'; }).join("") + '</select></label>' +
        '<div class="af-opts"><label class="on" data-mg-o="withdraw"><input type="radio" name="mg" checked> سحب الإحالة (يعود الموضوع لي)</label>' +
        (o.targets.length ? '<label data-mg-o="replace"><input type="radio" name="mg"> إحالة بديلة لشخص آخر</label>' : '') + '</div>' +
        '<label class="af-f" data-mg-p hidden>الشخص البديل<select data-mg-user>' + o.targets.map(function (t) { return '<option value="' + t.id + '">' + esc(t.name) + '</option>'; }).join("") + '</select></label>' +
        '<label class="af-f">السبب (إجباري)<textarea rows="3" data-mg-reason placeholder="اكتب هنا…"></textarea></label><div class="af-err" data-mg-err></div>' +
        '<div class="af-row"><button type="button" class="btn" data-af-close>إلغاء</button><button type="button" class="btn primary" data-mg-go>تنفيذ</button></div>';
      var mode = "withdraw";
      b.addEventListener("click", function (ev) {
        var m = ev.target.closest("[data-mg-o]");
        if (m) { mode = m.dataset.mgO; b.querySelectorAll("[data-mg-o]").forEach(function (x) { x.classList.toggle("on", x === m); }); m.querySelector("input").checked = true; b.querySelector("[data-mg-p]").hidden = mode !== "replace"; }
        if (ev.target.closest("[data-mg-go]")) {
          var opt = b.querySelector("[data-mg-item]").selectedOptions[0], reason = b.querySelector("[data-mg-reason]").value.trim();
          var err = b.querySelector("[data-mg-err]");
          if (!reason) { err.textContent = "اكتب السبب."; return; }
          var fd = new FormData(); fd.append("mode", mode); fd.append("reason", reason); fd.append("referral_id", opt.dataset.ref); fd.append("recipient_id", opt.value);
          if (mode === "replace") fd.append("new_user_id", b.querySelector("[data-mg-user]").value);
          post("/subjects/" + id + "/referrals-manage/", fd).then(function (j) { if (j.ok) back(); else err.textContent = j.error || "تعذّر التنفيذ"; });
        }
      });
    });
    d.addEventListener("click", function (ev) { if (ev.target.closest("[data-af-close]")) d.close(); });
  }

  document.addEventListener("click", function (e) {
    var ab = e.target.closest("[data-af-ackret]"); if (!ab) return;
    e.stopPropagation();
    var fd = new FormData(); fd.append("mode", "ack");
    post("/subjects/" + ab.dataset.afId + "/action/", fd).then(function () { back(); });
  }, true);

  document.addEventListener("click", function (e) {
    var mb = e.target.closest("[data-af-manage]"); if (!mb) return;
    e.stopPropagation(); manage(mb.dataset.afId);
  }, true);

  document.addEventListener("click", function (e) {
    var b = e.target.closest("[data-af-receive],[data-af-action]"); if (!b) return;
    e.stopPropagation();
    if (b.hasAttribute("data-af-receive")) receive(b.dataset.afId); else action(b.dataset.afId);
  }, true);

  // ملخص الإحالات والملاحظات: عند المرور بالماوس (وعلى اللمس يظهر في اللوحة الجانبية بالضغط)
  var fl = function (e) { return (e.files || []).map(function (f) { return '<a class="fl" href="' + esc(f.url) + '">📎 ' + esc(f.name) + '</a> '; }).join(''); };
  var evTable = function (events) {
    return '<table class="evt"><thead><tr><th>ماذا نُفّذ</th><th>ملاحظات التنفيذ</th><th>من نفّذ</th><th>تاريخ التنفيذ</th></tr></thead><tbody>' +
      events.map(function (e) {
        return '<tr><td>' + esc(e.what) + '</td><td>' + (e.notes ? esc(e.notes) : '<span class="none">—</span>') + (e.files && e.files.length ? '<div>' + fl(e) + '</div>' : '') +
          '</td><td>' + esc(e.who) + (e.role ? '<small>' + esc(e.role) + '</small>' : '') + '</td><td class="dt">' + esc(e.at) + '</td></tr>';
      }).join("") + '</tbody></table>';
  };
  var tip, cache = {}, timer, hideTimer, curRow, shownRow;
  var place = function (row, x) {
    var r = row.getBoundingClientRect(), w = tip.offsetWidth, h = tip.offsetHeight, vh = innerHeight, gap = 6, m = 8;
    tip.style.maxHeight = ""; tip.style.overflowY = "";
    var below = vh - r.bottom - gap - m, above = r.top - gap - m, top;
    if (h <= below) top = r.bottom + gap;
    else if (h <= above) top = r.top - gap - h;
    else if (h <= vh - 2 * m) top = Math.max(m, Math.min(r.bottom + gap, vh - m - h));
    else { top = m; tip.style.maxHeight = (vh - 2 * m) + "px"; tip.style.overflowY = "auto"; }
    tip.style.top = top + "px";
    var ab = row.querySelector("[data-af-receive],[data-af-action],[data-af-ackret],[data-af-seen]"), ac = ab && ab.closest("td"), minL = m;
    if (ac) { var cr = ac.getBoundingClientRect(); if (cr.left < innerWidth / 2) minL = Math.min(cr.right + m, innerWidth - w - m); }
    tip.style.left = Math.max(minL, Math.min(x - w / 2, innerWidth - w - m)) + "px";
  };
  var show = function (id, row, x) {
    var render = function (j) {
      if (!tip) {
        tip = document.createElement("div"); tip.className = "sl-tip"; document.body.appendChild(tip);
        tip.addEventListener("mouseenter", function () { clearTimeout(hideTimer); clearTimeout(timer); curRow = shownRow; });
        tip.addEventListener("mouseleave", function () { hide(); });
      }
      tip.innerHTML = '<h5>ملخص الإجراءات (الأقدم أولاً)</h5>' + (j.events.length ? evTable(j.events) : '<p class="muted">لا توجد إجراءات بعد.</p>');
      shownRow = row; tip.hidden = false; tip.style.visibility = "hidden"; place(row, x); tip.style.visibility = "";
    };
    if (cache[id]) return render(cache[id]);
    fetch("/subjects/" + id + "/timeline-json/", { credentials: "same-origin" }).then(function (r) { return r.ok ? r.json() : null; }).then(function (j) { if (j) { cache[id] = j; if (curRow === row) render(j); } });
  };
  var hide = function () { clearTimeout(timer); clearTimeout(hideTimer); hideTimer = setTimeout(function () { if (tip) tip.hidden = true; curRow = null; }, 300); };
  var inActs = function (n) {
    if (!n || !n.closest) return false;
    if (n.closest("button,a,input,select,label")) return true;
    var c = n.closest("td"); return !!(c && c.querySelector("[data-af-receive],[data-af-action],[data-af-ackret],[data-af-manage],[data-af-seen]"));
  };
  var target = function (e) { return e.target.closest && e.target.closest("[data-subject-row],[data-sl-card]"); };
  document.addEventListener("mouseover", function (e) {
    var t = target(e);
    if (t && inActs(e.target)) { clearTimeout(timer); clearTimeout(hideTimer); if (tip) tip.hidden = true; curRow = null; return; }
    if (!t || (e.relatedTarget && t.contains(e.relatedTarget) && !inActs(e.relatedTarget))) return;
    clearTimeout(hideTimer);
    var id = t.dataset.odId || t.dataset.slCard; clearTimeout(timer); curRow = t;
    timer = setTimeout(function () { show(id, t, e.clientX); }, 300);
  });
  document.addEventListener("mouseout", function (e) { var t = target(e); if (t && !(e.relatedTarget && (t.contains(e.relatedTarget) || (tip && tip.contains(e.relatedTarget))))) hide(); });
  document.addEventListener("click", function (e) { if (tip && tip.contains(e.target)) return; clearTimeout(timer); if (tip) tip.hidden = true; curRow = null; });
  // زر «تفاصيل» في السطر يفتح اللوحة الجانبية وفيها سجل الأحداث
  window.__slTimeline = function (id, box) {
    fetch("/subjects/" + id + "/timeline-json/", { credentials: "same-origin" }).then(function (r) { return r.ok ? r.json() : null; }).then(function (j) {
      if (!j) return;
      box.innerHTML = '<h4>ملخص الإجراءات</h4>' + (j.events.length ? evTable(j.events) : '<p class="sl-none">لا توجد إجراءات بعد.</p>');
    });
  };

  // تحديث حيّ بدون إعادة تحميل: نسأل الخادم كل بضع ثوانٍ بنفس الفلاتر والصفحة، ونستبدل الجدول والعدادات فقط عند التغيّر.
  (function () {
    var list = document.querySelector("[data-subject-list]"); if (!list) return;
    var sig = function (root) {
      var w = root.querySelector(".sl-wrap"); if (!w) return "";
      var t = w.querySelector("tbody"), c = w.querySelector("[data-sl-cards]");
      return (t ? t.innerHTML : "") + "|" + (c ? c.innerHTML : "");
    };
    var last = null, busy = false, fails = 0;
    var idle = function () {
      if (document.hidden) return false;
      if (document.querySelector("dialog[open]")) return false;
      if (tip && !tip.hidden) return false;
      var side = list.querySelector("[data-sl-side]"); if (side && !side.hidden) return false;
      if (list.querySelector(".row-chk:checked")) return false;
      return true;
    };
    var tick = function () {
      if (!window.__slInit || busy || !idle()) return;
      busy = true;
      if (last === null) last = sig(document);
      fetch(location.href, { credentials: "same-origin", cache: "no-store", headers: { "X-Requested-With": "live-refresh" } })
        .then(function (r) { if (!r.ok || r.redirected && /login/.test(r.url)) throw 0; return r.text(); })
        .then(function (html) {
          fails = 0;
          var doc = new DOMParser().parseFromString(html, "text/html"), nl = doc.querySelector("[data-subject-list]");
          if (!nl) return;
          var ns = sig(doc);
          if (ns !== last && idle()) {
            var swap = function (sel) { var o = list.querySelector(sel), n = nl.querySelector(sel); if (o && n) o.replaceWith(n); };
            swap(".sl-wrap"); swap("[data-sl-foot]");
            var op = list.querySelector(".pager"), np = nl.querySelector(".pager"); if (op && np) op.replaceWith(np);
            last = ns; window.__slInit();
          }
          var om = document.querySelector("nav.ox-menus"), nm = doc.querySelector("nav.ox-menus");
          if (om && nm && !om.querySelector(".open,[aria-expanded=true]") && om.textContent.replace(/\s+/g, "") !== nm.textContent.replace(/\s+/g, "")) om.innerHTML = nm.innerHTML;
        })
        .catch(function () { fails++; })
        .then(function () { busy = false; });
    };
    window.__slRefresh = function () {
      return fetch(location.href, { credentials: "same-origin", cache: "no-store", headers: { "X-Requested-With": "live-refresh" } })
        .then(function (r) { if (!r.ok || r.redirected && /login/.test(r.url)) throw 0; return r.text(); })
        .then(function (html) {
          var doc = new DOMParser().parseFromString(html, "text/html"), nl = doc.querySelector("[data-subject-list]");
          if (!nl) throw 0;
          var swap = function (sel) { var o = list.querySelector(sel), n = nl.querySelector(sel); if (o && n) o.replaceWith(n); };
          swap(".sl-wrap"); swap("[data-sl-foot]");
          var op = list.querySelector(".pager"), np = nl.querySelector(".pager"); if (op && np) op.replaceWith(np);
          last = sig(doc); window.__slInit();
        });
    };
    setInterval(function () { if (fails < 5) tick(); }, 8000);
  })();
})();
