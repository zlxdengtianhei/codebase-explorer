// `cbe site` name search: pages, sections, units and catalog symbols, matched on the name or the
// file path. The rows come from search-index.js (window.CBE_SITE_INDEX: [name, what, href]).
(function () {
  var rows = window.CBE_SITE_INDEX || [];
  var q = document.getElementById('q'), hits = document.getElementById('hits');
  if (!q || !hits) return;
  var root = document.body.getAttribute('data-root') || '';
  var LIMIT = 12;
  function rank(row, t) {
    var name = row[0].toLowerCase();
    if (name === t) return 0;
    if (name.indexOf(t) === 0) return 1;
    if (name.indexOf(t) >= 0) return 2;
    return row[1].toLowerCase().indexOf(t) >= 0 ? 3 : -1;
  }
  q.addEventListener('input', function () {
    var t = q.value.trim().toLowerCase();
    hits.innerHTML = '';
    if (t.length < 2) return;
    var found = [];
    for (var i = 0; i < rows.length; i++) {
      var r = rank(rows[i], t);
      if (r >= 0) found.push([r, i]);
    }
    found.sort(function (a, b) { return a[0] - b[0] || a[1] - b[1]; });
    found.slice(0, LIMIT).forEach(function (f) {
      var row = rows[f[1]];
      var li = document.createElement('li'), a = document.createElement('a'), s = document.createElement('span');
      a.href = root + row[2]; a.textContent = row[0];
      s.className = 'pf-num'; s.textContent = ' ' + row[1];
      li.appendChild(a); li.appendChild(s); hits.appendChild(li);
    });
    if (!found.length) { var li = document.createElement('li'); li.textContent = 'no match'; hits.appendChild(li); }
    else if (found.length > LIMIT) {
      var more = document.createElement('li'); more.className = 'pf-num';
      more.textContent = (found.length - LIMIT) + ' more; type more of the name'; hits.appendChild(more);
    }
  });
})();
