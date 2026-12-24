// `cbe site`: the folded panel under each unit. The rows come from relations-data.js, loaded once, when the
// first panel is opened: {places: [[name, file, href]], units: {anchor: {in, out, tests}}} (cbe.site.relations).
(function () {
  var root = document.body.getAttribute('data-root') || '';
  var SHOWN = 30, waiting = null;
  function make(tag, text, cls) {
    var node = document.createElement(tag);
    if (text) node.textContent = text;
    if (cls) node.className = cls;
    return node;
  }
  function item(places, row, lines, byName, own) {
    var place = places[row[0]], li = make('li'), name;
    if (place[2]) { name = make('a', place[0]); name.href = root + place[2]; } else name = make('span', place[0]);
    li.appendChild(name);
    li.appendChild(make('span', ' ' + place[1] + (lines.length ? (own ? ' \u00b7 used on L' : ' L') + lines.join(', L') : '') + (byName ? ' \u00b7 by name' : ''), 'pf-num'));
    return li;
  }
  // own: the lines are lines of this unit, not of the file the row names
  function list(panel, places, title, rows, lines, byName, own) {
    if (!rows.length) return;
    panel.appendChild(make('p', title + ' (' + rows.length + ')', 'pf-rel-title'));
    var ul = make('ul');
    function add(from, to) {
      rows.slice(from, to).forEach(function (row) { ul.appendChild(item(places, row, row[lines], row[byName], own)); });
    }
    add(0, SHOWN);
    panel.appendChild(ul);
    if (rows.length <= SHOWN) return;
    var more = make('button', 'Show ' + (rows.length - SHOWN) + ' more');
    more.type = 'button';
    more.addEventListener('click', function () { add(SHOWN); more.remove(); });
    panel.appendChild(more);
  }
  function fill(details) {
    var data = window.CBE_SITE_RELATIONS, row = data && data.units[details.getAttribute('data-unit')];
    var panel = make('div');
    function use(kind, which) { return (row ? row[kind] : []).filter(function (r) { return r[1] === which; }); }
    list(panel, data && data.places, 'Called from', use('in', 'call'), 2, 3);
    list(panel, data && data.places, 'Used as a type, base or value in', use('in', 'type'), 2, 3);
    list(panel, data && data.places, 'Imported in', use('in', 'import'), 2, 3);
    list(panel, data && data.places, 'Calls', use('out', 'call'), 2, 3, true);
    list(panel, data && data.places, 'Uses as a type, base or value', use('out', 'type'), 2, 3, true);
    list(panel, data && data.places, 'Imports', use('out', 'import'), 2, 3, true);
    list(panel, data && data.places, 'Tests', row ? row.tests : [], 1, 2);
    if (!data) panel.appendChild(make('p', 'relations-data.js could not be read'));
    else if (!panel.children.length) panel.appendChild(make('p', 'The code graph has no use, caller or test of it.'));
    details.appendChild(panel);
  }
  function whenLoaded(run) {
    if (window.CBE_SITE_RELATIONS) return run();
    if (waiting) return waiting.push(run);
    waiting = [run];
    var script = make('script');
    script.onload = script.onerror = function () {
      var all = waiting;
      waiting = null;
      all.forEach(function (each) { each(); });
    };
    script.src = root + 'relations-data.js';
    document.body.appendChild(script);
  }
  document.querySelectorAll('details.pf-rel').forEach(function (details) {
    details.addEventListener('toggle', function () {
      if (!details.open || details.getAttribute('data-filled')) return;
      details.setAttribute('data-filled', '1');
      whenLoaded(function () { fill(details); });
    });
  });
})();
