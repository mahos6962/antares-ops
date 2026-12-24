// Comp pages only.
(function () {
  var title = document.querySelector('.comp h1, .comp h2');
  document.title = 'Antares 6962 – ' + (title ? title.textContent.trim() : 'Comp');

  document.querySelectorAll('[data-open]').forEach(function (b) {
    b.addEventListener('click', function () { document.getElementById(b.dataset.open).showModal(); });
  });
  document.querySelectorAll('[data-close]').forEach(function (b) {
    b.addEventListener('click', function () { b.closest('dialog').close(); });
  });
  document.querySelectorAll('form[data-confirm]').forEach(function (f) {
    if (!f.closest('#stock, #matches')) f.addEventListener('submit', function (e) { if (!confirm(f.dataset.confirm)) e.preventDefault(); });
  });
  document.addEventListener('submit', function (e) {  // these parts are replaced while you use the page, so ask from out here
    if (e.target.matches('#stock form[data-confirm], #matches form[data-confirm]') && !confirm(e.target.dataset.confirm)) e.preventDefault();
  });
  // Carpool: picking a day fills in its date and leaving time.
  document.querySelectorAll('[data-trip-day]').forEach(function (s) {
    s.addEventListener('change', function () {
      var day = s.selectedOptions[0].dataset, form = s.closest('form');
      form.querySelector('[name=date]').value = day.date;
      form.querySelector('[name=departs]').value = day.departs;
    });
  });
  document.querySelectorAll('form[data-riders]').forEach(function (f) {
    f.addEventListener('submit', function (e) {
      var lost = f.dataset.riders - f.querySelector('[name=seats]').value;
      if (lost > 0 && !confirm('That\'s fewer seats than riders. The last ' + lost + ' to join will lose their seat. Save anyway?')) e.preventDefault();
    });
  });
  // Rooms: search the names, and don't pick more people than fit.
  document.querySelectorAll('form[data-pick]').forEach(function (f) {
    var chips = [].slice.call(f.querySelectorAll('.chip')), max = +f.dataset.pick;
    f.querySelector('[data-find]').addEventListener('input', function (e) {
      var q = e.target.value.trim().toLowerCase();
      chips.forEach(function (c) { c.hidden = !c.firstChild.checked && c.textContent.toLowerCase().indexOf(q) < 0; });
    });
    f.addEventListener('change', function () {
      var n = f.querySelectorAll('[name=people]:checked').length;
      f.querySelector('[data-left]').textContent = n ? n + ' of ' + max + ' picked.' : 'Pick up to ' + max + '.';
      chips.forEach(function (c) { c.firstChild.disabled = n >= max && !c.firstChild.checked; });
    });
    f.addEventListener('keydown', function (e) { if (e.key === 'Enter' && e.target.matches('[data-find]')) e.preventDefault(); });
  });
  // Packing. Checking something off updates the list in place, so you keep your spot.
  function fill(form, values) {
    Object.keys(values).forEach(function (k) { if (form.elements[k]) form.elements[k].value = values[k]; });
  }
  function packShow() {
    var show = document.getElementById('pack-show'), any = false;
    if (!show) return;
    document.querySelectorAll('.comp-bin').forEach(function (bin) {
      var seen = false;
      bin.querySelectorAll('.comp-item').forEach(function (i) {
        i.hidden = !!show.value && i.dataset[show.value] !== '1';
        seen = seen || !i.hidden;
      });
      bin.hidden = !seen;
      any = any || seen;
    });
    document.getElementById('pack-none').hidden = any;
  }
  function takeAmount(from) {
    var box = from.form.querySelector('[data-amount]');
    box.hidden = !from.value;
    box.querySelector('input').required = !!from.value;
  }
  // Inventory: search and subteam. The subteam stays picked while you move between views.
  var find = document.getElementById('stock-find'), team = document.getElementById('stock-team');
  function stockShow() {
    if (!find) return;
    var words = find.value.trim().toLowerCase().split(/\s+/), any = false, on = find.value.trim() || team.value;
    document.querySelectorAll('#stock .comp-bin').forEach(function (bin) {
      var seen = false;
      bin.querySelectorAll('.comp-item').forEach(function (i) {
        i.hidden = !!(team.value && i.dataset.team !== team.value) || !words.every(function (w) { return i.dataset.find.indexOf(w) >= 0; });
        seen = seen || !i.hidden;
      });
      bin.hidden = !seen;
      any = any || seen;
    });
    document.getElementById('stock-none').hidden = any || !on || !document.querySelector('#stock .comp-bin');
  }
  if (find) {
    try { team.value = sessionStorage.getItem('comp-team') || ''; } catch (e) { /* private browsing */ }
    find.addEventListener('input', stockShow);
    team.addEventListener('change', function () {
      try { sessionStorage.setItem('comp-team', team.value); } catch (e) { /* private browsing */ }
      stockShow();
    });
    window.addEventListener('pageshow', stockShow);
    stockShow();
  }
  document.addEventListener('click', function (e) {
    var b = e.target.closest('[data-dialog]');
    if (!b) return;
    var box = document.getElementById(b.dataset.dialog), form = box.querySelector('form');
    if (b.dataset.action) form.action = b.dataset.action;
    box.querySelector('[data-text]').textContent = b.dataset.text;
    fill(form, JSON.parse(b.dataset.values));
    box.showModal();
  });
  document.addEventListener('change', function (e) {
    if (e.target.id === 'pack-show') packShow();
    if (e.target.name === 'stock_item_id') takeAmount(e.target);
  });
  document.addEventListener('submit', function (e) {
    var f = e.target, list = document.querySelector('#packing, #stock');
    if (!f.matches('[data-check]') || !list) return;
    e.preventDefault();
    var button = f.querySelector('button'), id = f.closest('.comp-item').id, label = button.getAttribute('aria-label');
    button.disabled = true;
    fetch(f.action, {method: 'POST', body: new URLSearchParams(new FormData(f))}).then(function (r) {
      if (!r.ok) throw r;
      return r.text();
    }).then(function (html) {
      var page = new DOMParser().parseFromString(html, 'text/html'), fresh = page.getElementById(list.id);
      if (!fresh) { location.reload(); return; }
      var show = (document.getElementById('pack-show') || {}).value;
      page.querySelectorAll('.flash').forEach(function (n) { fresh.prepend(n); });
      list.replaceWith(fresh);
      if (document.getElementById('pack-show')) document.getElementById('pack-show').value = show;
      packShow();
      stockShow();
      var again = [].slice.call(document.querySelectorAll('#' + id + ' button')).find(function (b) { return b.getAttribute('aria-label') === label; });
      if (again) again.focus({preventScroll: true});
    }).catch(function () {
      button.disabled = false;
      alert("That didn't save. Check your connection and try again.");
    });
  });
  document.addEventListener('click', function (e) {
    var b = e.target.closest('[data-edit], [data-assign], [data-gone]');
    if (!b) return;
    var box = document.getElementById('edit' in b.dataset ? 'pack-edit' : 'assign' in b.dataset ? 'pack-assign' : 'pack-gone');
    var form = box.querySelector('form'), text = box.querySelector('[data-text]');
    if ('edit' in b.dataset) {
      form.action = b.dataset.edit;
      box.querySelector('form[data-delete]').action = b.dataset.delete;
      fill(form, JSON.parse(b.dataset.values));
    } else if ('assign' in b.dataset) {
      form.elements.bin.value = b.dataset.assign;
      text.textContent = b.dataset.label + ': ' + b.dataset.count + ' without an owner. The rest stay as they are.';
    } else {
      form.action = b.dataset.gone;
      text.textContent = b.dataset.name;
      var from = form.elements.stock_item_id;
      if (from) {  // suggest the inventory item with the same name; nothing changes until a button is pressed
        var same = [].slice.call(from.options).find(function (o) { return (o.dataset.name || '').toLowerCase() === b.dataset.name.toLowerCase(); });
        from.value = same ? same.value : '';
        form.elements.stock_taken.value = b.dataset.count;
        takeAmount(from);
      }
    }
    box.showModal();
  });
  // Matches: while the page is open, ask now and then whether there's something new, and swap it in.
  (function () {
    if (!document.querySelector('[data-live]')) return;
    var timer;
    function again(ms) { clearTimeout(timer); timer = setTimeout(ping, ms); }
    function ping() {
      var line = document.querySelector('[data-live]');
      if (!line || document.hidden) return;
      fetch(line.dataset.live).then(function (r) {
        if (!r.ok || r.redirected) throw r;
        return r.json();
      }).then(function (now) {
        line.textContent = now.text;
        again(now.busy ? 2000 : 30000);
        if (now.stamp === line.dataset.stamp) return;
        return fetch(location.href).then(function (r) { return r.text(); }).then(function (html) {
          var fresh = new DOMParser().parseFromString(html, 'text/html').getElementById('matches');
          if (fresh) document.getElementById('matches').replaceWith(fresh);
        });
      }).catch(function () {
        line.textContent = 'No connection to the dashboard. This is from when you opened the page.';
        again(30000);
      });
    }
    document.addEventListener('visibilitychange', function () { if (!document.hidden) ping(); });
    ping();
  })();
  var print = document.getElementById('print');
  if (print) print.addEventListener('click', function () { window.print(); });
  // Days on the competition form. Dates and times carry down to days that are still blank, so a usual
  // weekend only needs its first date and one set of match times.
  function nextDay(iso) {
    var d = new Date(iso + 'T12:00:00Z');
    d.setUTCDate(d.getUTCDate() + 1);
    return d.toISOString().slice(0, 10);
  }
  var days = document.getElementById('comp-days');
  if (days) {
    var usual = JSON.parse(days.dataset.audience);  // who each type of day is usually for
    document.getElementById('add-day').addEventListener('click', function () {
      var rows = days.querySelectorAll('.comp-dayrow'), last = rows[rows.length - 1], row = last.cloneNode(true);
      row.querySelectorAll('input').forEach(function (i) { i.value = last.querySelector('[name=' + i.name + ']').value; });
      row.querySelector('[name=event_id]').value = '';
      var date = row.querySelector('[name=date]');
      if (date.value) date.value = nextDay(date.value);
      row.querySelector('[name=type]').value = 'match';
      row.querySelector('[name=audience]').value = usual.match;
      days.appendChild(row);
      date.focus();
    });
    days.addEventListener('change', function (e) {
      var name = e.target.name, rows = [].slice.call(days.querySelectorAll('.comp-dayrow'));
      var at = rows.indexOf(e.target.closest('.comp-dayrow')), type = rows[at].querySelector('[name=type]').value;
      if (name === 'type') rows[at].querySelector('[name=audience]').value = usual[type];  // still changeable
      if (!e.target.value || name === 'type' || name === 'audience') return;
      for (var i = at + 1, last = e.target.value; i < rows.length; i++) {
        var field = rows[i].querySelector('[name=' + name + ']');
        if (name === 'date') {
          if (field.value) break;
          last = field.value = nextDay(last);
        } else if (!field.value && rows[i].querySelector('[name=type]').value === type) field.value = last;
      }
    });
    days.addEventListener('click', function (e) {
      if (!e.target.matches('[data-remove-day]')) return;
      var row = e.target.closest('.comp-dayrow');
      if (row.querySelector('[name=event_id]').value &&
          !confirm("Remove this day? When you save, its event and everyone's plans for it are deleted.")) return;
      row.remove();
    });
    document.getElementById('comp-form').addEventListener('submit', function (e) {
      e.target.querySelector('[type=submit]').disabled = true;  // no double saves
    });
    window.addEventListener('pageshow', function () { document.querySelector('#comp-form [type=submit]').disabled = false; });
  }
  var pick = document.querySelector('#comp-switch select');
  if (pick) pick.addEventListener('change', function () { location.href = pick.dataset.base + '/' + pick.value; });
})();
