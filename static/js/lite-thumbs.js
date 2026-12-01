/* معاينة مصغّرة للملفات المختارة قبل الرفع (lite): صورة فعلية للصور، وأيقونة بنوع الملف لغيرها */
(function () {
  var IMG = /\.(jpe?g|png|gif|webp|bmp)$/i;
  function ext(n) { var m = /\.([^.]+)$/.exec(n || ''); return (m ? m[1] : 'file').slice(0, 4).toUpperCase(); }
  function kind(n) {
    var e = ext(n).toLowerCase();
    return { pdf: 'pdf', doc: 'word', docx: 'word', xls: 'excel', xlsx: 'excel', csv: 'excel', ppt: 'ppt', pptx: 'ppt', txt: 'txt', zip: 'zip', rar: 'zip' }[e] || 'file';
  }
  function render(inp, box) {
    box.querySelectorAll('img[data-u]').forEach(function (i) { URL.revokeObjectURL(i.dataset.u); });
    box.innerHTML = '';
    [].forEach.call(inp.files, function (f) {
      var it = document.createElement('div'); it.className = 'th-item';
      var th;
      if (IMG.test(f.name) || (f.type || '').indexOf('image/') === 0) {
        th = document.createElement('img'); th.className = 'th'; th.alt = f.name;
        th.dataset.u = th.src = URL.createObjectURL(f);
      } else {
        th = document.createElement('span'); th.className = 'th th-k th-' + kind(f.name); th.textContent = ext(f.name);
      }
      var nm = document.createElement('span'); nm.className = 'th-name'; nm.textContent = f.name;
      it.appendChild(th); it.appendChild(nm); box.appendChild(it);
    });
  }
  document.querySelectorAll('input[type=file][data-lite-thumbs]').forEach(function (inp) {
    var box = document.createElement('div'); box.className = 'th-list';
    inp.parentNode.appendChild(box);
    inp.addEventListener('change', function () { render(inp, box); });
  });
})();
