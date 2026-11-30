/* نافذة منبثقة لتفاصيل الموضوع (نمط Odoo): تُفتح من زر «تفاصيل» في الجدول والبطاقات، وفيها المستندات تُعرض داخل نفس النافذة. */
(function () {
  "use strict";
  var esc = function (s) { return String(s == null ? "" : s).replace(/[&<>"']/g, function (c) { return { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]; }); };
  var dlg = null, state = null;

  function build() {
    dlg = document.createElement("dialog");
    dlg.className = "sm-dlg";
    dlg.setAttribute("aria-labelledby", "sm-title");
    dlg.innerHTML =
      '<div class="sm-head"><button type="button" class="sm-back" data-sm-back hidden aria-label="رجوع إلى الموضوع">‹ رجوع</button><h3 id="sm-title" class="sm-title"></h3><button type="button" class="sm-x" data-sm-close aria-label="إغلاق">✕</button></div>' +
      '<div class="sm-body" data-sm-body tabindex="-1"></div>' +
      '<div class="sm-foot" data-sm-foot></div>';
    document.body.appendChild(dlg);
    dlg.addEventListener("click", function (e) {
      if (e.target === dlg) return dlg.close();
      if (e.target.closest("[data-sm-close]")) return dlg.close();
      if (e.target.closest("[data-sm-back]")) return showSubject();
      var d = e.target.closest("[data-sm-doc]"); if (d) return showDoc(+d.dataset.smDoc);
      if (e.target.closest("[data-af-action],[data-af-receive]")) dlg.close();
    });
    dlg.addEventListener("close", function () { state = null; });
  }

  function tags(d) {
    return '<span class="pill ' + esc(d.odTone) + '">' + esc(d.odStatus) + '</span>' +
      '<span class="sd-tag" data-prio="' + esc(d.odPrio) + '">' + esc(d.odPrio) + '</span>' +
      (d.odSecret || d.odConf !== "عادي" ? '<span class="sd-tag ' + (d.odSecret ? "sd-tag-secret" : "sd-tag-conf") + '">' + esc(d.odConf) + '</span>' : "") +
      (d.odOverdue ? '<span class="sd-tag" data-prio="عاجل جداً">متأخر</span>' : "");
  }
  function sec(title, count, body) {
    return '<section class="sm-sec"><h4>' + title + (count != null ? ' <span class="sm-cnt">' + Number(count).toLocaleString("ar") + '</span>' : "") + '</h4>' + (body || '<p class="sm-none">لا يوجد</p>') + '</section>';
  }

  function footer(d, p) {
    var h = '<button type="button" class="btn" data-sm-close>إغلاق</button><span class="sm-grow"></span>';
    h += '<a class="btn" href="' + esc(d.odHref) + '" autofocus>فتح كامل</a>';
    if (d.odRec) h += d.odRecPending ? '<button type="button" class="btn ok" data-af-receive data-af-id="' + esc(d.odId) + '">استلام</button>' : '<button type="button" class="btn primary" data-af-action data-af-id="' + esc(d.odId) + '">إجراء</button>';
    else if (p && p.can_act) h += '<button type="button" class="btn primary" data-af-action data-af-id="' + esc(d.odId) + '">إجراء</button>';
    return h;
  }

  function pathHtml(p) {
    if (!p) return '<p class="sm-none">جارٍ التحميل…</p>';
    var steps = (p.recent_referrals || []).slice().reverse().map(function (r) { return '<li><b>' + esc(r.referred_by) + '</b> ← ' + esc(r.targets) + '<small>' + esc(r.purpose) + ' · ' + esc(r.created_at) + '</small></li>'; });
    steps.push('<li class="now"><b>' + esc(p.status_label) + '</b><small>عند: ' + esc(p.current_owner) + '</small></li>');
    return '<ol class="sm-path">' + steps.join("") + '</ol>';
  }
  function eventsHtml(ev) {
    if (ev === null) return '<p class="sm-none">جارٍ التحميل…</p>';
    if (ev === false) return '<p class="sm-none">تعذّر تحميل الأحداث.</p>';
    if (!ev.length) return '<p class="sm-none">لا توجد إجراءات بعد.</p>';
    return '<ul class="sm-ev">' + ev.slice(-5).reverse().map(function (e) { return '<li>' + esc(e.what) + '<small>' + esc(e.who) + ' · ' + esc(e.at) + '</small></li>'; }).join("") + '</ul>';
  }
  function docsHtml(p) {
    if (!p) return '<p class="sm-none">جارٍ التحميل…</p>';
    var docs = p.attachments || [];
    if (!docs.length) return '<p class="sm-none">لا توجد مستندات.</p>';
    return '<ul class="sm-docs">' + docs.map(function (a, i) { return '<li><button type="button" class="sm-doc" data-sm-doc="' + i + '"><span class="sm-doc-ic">📄</span><span class="sm-doc-t"><b>' + esc(a.doc_title) + '</b><small>' + esc(a.filename) + ' · ' + esc(a.doc_type) + '</small></span></button></li>'; }).join("") + '</ul>';
  }

  function showSubject() {
    var s = state, d = s.d, p = s.p;
    dlg.querySelector("[data-sm-back]").hidden = true;
    dlg.querySelector(".sm-title").textContent = d.odNum + " · " + d.odTitle;
    var c = (p && p.summary_counts) || {};
    var chips = p ? '<div class="sm-chips"><span>الإحالات <b>' + Number(c.referrals || 0).toLocaleString("ar") + '</b></span><span>المهام <b>' + Number(c.tasks || 0).toLocaleString("ar") + '</b></span><span>القرارات <b>' + Number(c.decisions || 0).toLocaleString("ar") + '</b></span><span>المذكرات <b>' + Number(p.memos_count || 0).toLocaleString("ar") + '</b></span></div>' : "";
    dlg.querySelector("[data-sm-body]").innerHTML =
      '<div class="sm-grid"><div class="sm-col">' +
      '<div class="sm-tags">' + tags(d) + '</div>' +
      '<dl class="sm-dl"><dt>' + esc(d.odPaperlbl || "رقم الوارد ورقياً") + '</dt><dd>' + esc(d.odPaper || "—") + '</dd><dt>النوع</dt><dd>' + esc(d.odType) + '</dd><dt>القطاع / الوحدة</dt><dd>' + esc(d.odSector) + '</dd><dt>المسؤول الحالي</dt><dd>' + esc(d.odOwner) + '</dd><dt>الاستحقاق</dt><dd>' + esc(d.odDue) + '</dd></dl>' +
      (p && p.description ? sec("الوصف", null, '<p class="sm-desc">' + esc(p.description) + '</p>') : "") +
      sec("مسار المعاملة", null, pathHtml(p)) +
      '</div><div class="sm-col">' + chips +
      sec("آخر الأحداث", null, eventsHtml(s.ev)) +
      sec("المستندات", p ? (p.attachments || []).length : null, docsHtml(p)) +
      '</div></div>';
    dlg.querySelector("[data-sm-foot]").innerHTML = footer(d, p);
  }

  function showDoc(i) {
    var a = (state.p.attachments || [])[i]; if (!a) return;
    dlg.querySelector("[data-sm-back]").hidden = false;
    dlg.querySelector(".sm-title").textContent = a.filename;
    var k = a.preview_kind, view;
    if (k === "image") view = '<div class="sm-img"><img src="' + esc(a.preview_url) + '" alt="' + esc(a.filename) + '"></div>';
    else if (k === "pdf" || k === "text" || k === "csv" || k === "json") view = '<iframe class="sm-frame" src="' + esc(a.preview_url) + '" title="' + esc(a.filename) + '"></iframe>';
    else view = '<div class="sm-nopv"><p>لا تتوفر معاينة داخل النافذة لهذا النوع من الملفات.</p><p class="sm-none">افتح الصفحة الكاملة للمعاينة أو نزّل الملف.</p></div>';
    var size = a.file_size ? Math.max(1, Math.round(a.file_size / 1024)).toLocaleString("ar") + " ك.ب" : "";
    dlg.querySelector("[data-sm-body]").innerHTML = '<div class="sm-docmeta"><b>' + esc(a.doc_title) + '</b><span>' + esc(a.doc_type) + (size ? " · " + size : "") + '</span></div>' + view;
    dlg.querySelector("[data-sm-foot]").innerHTML = '<button type="button" class="btn" data-sm-back>‹ رجوع إلى الموضوع</button><span class="sm-grow"></span><a class="btn" href="' + esc(a.full_page_url) + '">فتح الصفحة الكاملة</a><a class="btn primary" href="' + esc(a.download_url) + '">تنزيل</a>';
  }

  function rowData(id) {
    var r = document.querySelector('[data-subject-row][data-od-id="' + id + '"]');
    return r ? { row: r, d: Object.assign({}, r.dataset) } : null;
  }

  function open(id) {
    var got = rowData(id); if (!got) return;
    if (!dlg) build();
    state = { d: got.d, p: null, ev: null };
    showSubject();
    if (!dlg.open) dlg.showModal();
    var mine = state;
    var json = function (url) { return fetch(url, { credentials: "same-origin", headers: { Accept: "application/json" } }).then(function (r) { if (!r.ok) throw new Error(r.status); return r.json(); }); };
    if (got.d.odPreview) json(got.d.odPreview).then(function (p) { if (state === mine) { mine.p = p; showSubject(); } }).catch(function () { if (state === mine) { mine.p = { attachments: [], recent_referrals: [], status_label: got.d.odStatus, current_owner: got.d.odOwner }; showSubject(); } });
    json("/subjects/" + id + "/timeline-json/").then(function (j) { if (state === mine) { mine.ev = j.events || []; showSubject(); } }).catch(function () { if (state === mine) { mine.ev = false; showSubject(); } });
  }

  window.__slModal = { open: open };
})();
