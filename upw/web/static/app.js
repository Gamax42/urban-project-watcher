/* Urban Project Watcher front-end helpers (Leaflet maps and small form behaviours). */
(function () {
  'use strict';

  var TILE_URL = 'https://tile.openstreetmap.org/{z}/{x}/{y}.png';
  var ATTRIBUTION = '&copy; <a href="https://www.openstreetmap.org/copyright">OpenStreetMap</a>';
  var LIEGE = [50.6326, 5.5797];
  var COLORS = { ongoing: '#3f8f3a', upcoming: '#2f7fbf', ended: '#7a7f86', removed: '#a8432f', unknown: '#c08a1e' };

  function escapeHtml(s) {
    return String(s == null ? '' : s).replace(/[&<>"']/g, function (c) {
      return { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c];
    });
  }

  function baseMap(el, center, zoom) {
    var map = L.map(el).setView(center || LIEGE, zoom || 13);
    L.tileLayer(TILE_URL, {
      maxZoom: 19,
      attribution: ATTRIBUTION,
      referrerPolicy: 'strict-origin-when-cross-origin',
    }).addTo(map);
    return map;
  }

  function dotIcon(state) {
    return L.divIcon({
      className: '',
      html: '<i class="dot ' + state + '" style="width:16px;height:16px;margin:0"></i>',
      iconSize: [16, 16],
      iconAnchor: [8, 8]
    });
  }

  // Confirmation for destructive forms and buttons.
  document.addEventListener('submit', function (e) {
    var msg = e.target.getAttribute('data-confirm');
    if (msg && !window.confirm(msg)) { e.preventDefault(); }
  });
  document.addEventListener('click', function (e) {
    var el = e.target.closest('[data-confirm-click]');
    if (el && !window.confirm(el.getAttribute('data-confirm-click'))) { e.preventDefault(); }
  });

  var UPW = {};

  UPW.mainMap = function (el) {
    if (!el) { return; }
    var map = baseMap(el);
    var cluster = L.markerClusterGroup({ maxClusterRadius: 40 });
    map.addLayer(cluster);
    var byState = {};   // state -> markers
    var items = document.querySelectorAll('.legend-item[data-state]');
    var legend = document.getElementById('map-legend');
    if (legend) {
      // Move the legend into the map as a Leaflet control; clicks on it must not move the map.
      var control = L.control({ position: 'topright' });
      control.onAdd = function () {
        L.DomEvent.disableClickPropagation(legend);
        L.DomEvent.disableScrollPropagation(legend);
        return legend;
      };
      control.addTo(map);
    }

    // The legend doubles as a filter: a checkbox per state shows or hides its points.
    function refresh() {
      var shown = 0;
      cluster.clearLayers();
      items.forEach(function (item) {
        var markers = byState[item.dataset.state] || [];
        item.querySelector('.legend-count').textContent = markers.length;
        item.hidden = !markers.length;
        if (item.querySelector('input').checked) {
          cluster.addLayers(markers);
          shown += markers.length;
        }
      });
      var total = document.getElementById('map-count');
      if (total) { total.textContent = el.dataset.count.replace('%(num)s', shown); }
    }
    items.forEach(function (item) { item.querySelector('input').addEventListener('change', refresh); });

    fetch(el.dataset.source, { credentials: 'same-origin' })
      .then(function (r) { return r.json(); })
      .then(function (data) {
        var features = data.features || [];
        features.forEach(function (f) {
          var p = f.properties;
          var c = f.geometry.coordinates;
          var marker = L.marker([c[1], c[0]], { icon: dotIcon(p.state) });
          marker.bindPopup(
            '<strong>' + escapeHtml(p.address) + '</strong><br>' +
            escapeHtml(p.subject) + '<br><small>' + escapeHtml(p.file_number) + ' · ' + escapeHtml(p.period) + '</small>' +
            (p.approximate ? '<br><small><em>' + escapeHtml(el.dataset.approx) + '</em></small>' : '') +
            '<br><a href="' + escapeHtml(p.url) + '">' + escapeHtml(el.dataset.details) + ' →</a>'
          );
          (byState[p.state] = byState[p.state] || []).push(marker);
        });
        refresh();
        var bounds = cluster.getLayers().length ? cluster.getBounds()
          : L.featureGroup([].concat.apply([], Object.keys(byState).map(function (k) { return byState[k]; }))).getBounds();
        if (bounds.isValid()) { map.fitBounds(bounds, { padding: [30, 30], maxZoom: 16 }); }
      });
  };

  UPW.miniMap = function (el) {
    if (!el) { return; }
    var points = JSON.parse(el.dataset.points || '[]');
    if (!points.length) { return; }
    var map = baseMap(el, [points[0].lat, points[0].lon], 17);
    var group = L.featureGroup();
    points.forEach(function (p) {
      var m = L.marker([p.lat, p.lon]).bindPopup(escapeHtml(p.label) +
        (p.status === 'approximate' ? '<br><small><em>' + escapeHtml(el.dataset.approx) + '</em></small>' : ''));
      group.addLayer(m);
    });
    group.addTo(map);
    if (points.length > 1) { map.fitBounds(group.getBounds(), { padding: [40, 40], maxZoom: 17 }); }
  };

  // Alert preview: the radius circle (if any) and the matching announcements, coloured by state.
  UPW.alertMap = function (el) {
    if (!el) { return; }
    var points = JSON.parse(el.dataset.points || '[]');
    var circle = JSON.parse(el.dataset.circle || 'null');
    var map = baseMap(el);
    var group = L.featureGroup().addTo(map);
    if (circle) {
      L.circle([circle.lat, circle.lon], { radius: circle.radius, color: '#3a7d34', weight: 2, fillOpacity: 0.08 }).addTo(group);
    }
    points.forEach(function (p) {
      L.marker([p.lat, p.lon], { icon: dotIcon(p.state) })
        .bindPopup('<strong>' + escapeHtml(p.label) + '</strong><br><a href="' + escapeHtml(p.url) + '">' +
                   escapeHtml(el.dataset.details) + ' →</a>')
        .addTo(group);
    });
    var bounds = group.getBounds();
    if (bounds.isValid()) { map.fitBounds(bounds, { padding: [30, 30], maxZoom: 17 }); }
  };

  UPW.pickMap = function (el, latInput, lonInput, onPick) {
    if (!el) { return null; }
    var lat = parseFloat(latInput.value), lon = parseFloat(lonInput.value);
    var has = !isNaN(lat) && !isNaN(lon);
    var map = baseMap(el, has ? [lat, lon] : LIEGE, has ? 16 : 13);
    var marker = has ? L.marker([lat, lon]).addTo(map) : null;
    function set(latlng) {
      latInput.value = latlng.lat.toFixed(6);
      lonInput.value = latlng.lng.toFixed(6);
      if (marker) { marker.setLatLng(latlng); } else { marker = L.marker(latlng).addTo(map); }
      if (onPick) { onPick(latlng); }
    }
    map.on('click', function (e) { set(e.latlng); });
    return { map: map, set: set };
  };

  UPW.alertForm = function (form, geocodeUrl) {
    if (!form) { return; }
    var latInput = form.querySelector('input[name=latitude]');
    var lonInput = form.querySelector('input[name=longitude]');
    var radiusSelect = form.querySelector('select[name=radius_m]');
    var labelInput = form.querySelector('input[name=center_label]');
    var mapEl = document.getElementById('alert-map');
    var circle = null;
    var picker = null;

    function drawCircle() {
      if (!picker) { return; }
      var lat = parseFloat(latInput.value), lon = parseFloat(lonInput.value);
      if (isNaN(lat) || isNaN(lon)) { return; }
      var r = parseInt(radiusSelect.value, 10) || 300;
      if (circle) { circle.setLatLng([lat, lon]).setRadius(r); }
      else { circle = L.circle([lat, lon], { radius: r, color: '#3a7d34' }).addTo(picker.map); }
      picker.map.fitBounds(circle.getBounds(), { padding: [20, 20] });
    }

    function showMode() {
      var mode = form.querySelector('input[name=match_type]:checked').value;
      form.querySelectorAll('[data-mode]').forEach(function (d) { d.hidden = d.dataset.mode !== mode; });
      if (mode === 'radius' && !picker) {
        picker = UPW.pickMap(mapEl, latInput, lonInput, drawCircle);
        drawCircle();
      }
      if (picker) { setTimeout(function () { picker.map.invalidateSize(); }, 50); }
    }

    form.querySelectorAll('input[name=match_type]').forEach(function (r) { r.addEventListener('change', showMode); });
    radiusSelect.addEventListener('change', drawCircle);
    showMode();

    var search = document.getElementById('place-search');
    var results = document.getElementById('place-results');
    function doSearch() {
      var q = search.value.trim();
      if (q.length < 3) { return; }
      results.innerHTML = '<li aria-busy="true"></li>';
      fetch(geocodeUrl + '?q=' + encodeURIComponent(q), { credentials: 'same-origin' })
        .then(function (r) { return r.json(); })
        .then(function (items) {
          results.innerHTML = '';
          if (!Array.isArray(items)) { results.innerHTML = '<li>' + escapeHtml(mapEl.dataset.error) + '</li>'; return; }
          if (!items.length) { results.innerHTML = '<li>' + escapeHtml(mapEl.dataset.noResult) + '</li>'; return; }
          items.forEach(function (it) {
            var li = document.createElement('li');
            li.textContent = it.label;
            li.addEventListener('click', function () {
              picker.set(L.latLng(it.lat, it.lon));
              labelInput.value = it.label.split(',').slice(0, 3).join(',');
              results.innerHTML = '';
            });
            results.appendChild(li);
          });
        })
        .catch(function () { results.innerHTML = '<li>' + escapeHtml(mapEl.dataset.error) + '</li>'; });
    }
    document.getElementById('place-search-btn').addEventListener('click', doSearch);
    search.addEventListener('keydown', function (e) { if (e.key === 'Enter') { e.preventDefault(); doSearch(); } });
  };

  // Light/dark switch: the choice is remembered in this browser (default: follow the system).
  document.addEventListener('click', function (e) {
    if (!e.target.closest('[data-theme-toggle]')) { return; }
    var root = document.documentElement;
    var next = root.getAttribute('data-theme-effective') === 'dark' ? 'light' : 'dark';
    root.setAttribute('data-theme', next);
    root.setAttribute('data-theme-effective', next);
    try { localStorage.setItem('upw-theme', next); } catch (err) {}
  });

  // Page widgets are declared with data attributes (no inline scripts: see the CSP header).
  document.addEventListener('DOMContentLoaded', function () {
    document.querySelectorAll('[data-upw-init]').forEach(function (el) {
      var kind = el.getAttribute('data-upw-init');
      if (kind === 'mainMap') { UPW.mainMap(el); }
      else if (kind === 'miniMap') { UPW.miniMap(el); }
      else if (kind === 'alertMap') { UPW.alertMap(el); }
      else if (kind === 'alertForm') { UPW.alertForm(el, el.getAttribute('data-geocode-url')); }
      else if (kind === 'pickMap') {
        var form = el.closest('form');
        UPW.pickMap(el, form.querySelector('input[name=latitude]'), form.querySelector('input[name=longitude]'));
      }
    });
    var redirect = document.querySelector('[data-upw-redirect]');
    if (redirect) {
      setTimeout(function () { window.location.href = redirect.getAttribute('data-upw-redirect'); },
                 parseInt(redirect.getAttribute('data-delay'), 10) || 15000);
    }
  });

  // Filters: the map page reloads as soon as a filter changes (the list page uses htmx).
  document.addEventListener('change', function (e) {
    var form = e.target.closest('form[data-autosubmit]');
    if (form) { form.requestSubmit(); }
  });
  // Live filters: leave empty fields out of the URL, so that it stays short and shareable.
  document.addEventListener('htmx:configRequest', function (e) {
    var form = e.detail.elt;
    if (!form.matches || !form.matches('form.filters')) { return; }
    var params = e.detail.parameters;
    var keys = [];
    if (typeof params.keys === 'function') { for (var k of params.keys()) { keys.push(k); } }
    else { keys = Object.keys(params); }
    var hasDate = ['date_from', 'date_to'].some(function (k) {
      var v = typeof params.get === 'function' ? params.get(k) : params[k];
      return v;
    });
    keys.forEach(function (k) {
      var v = typeof params.get === 'function' ? params.get(k) : params[k];
      if (v === '' || v == null || (k === 'date_field' && !hasDate)) {
        if (typeof params.delete === 'function') { params.delete(k); } else { delete params[k]; }
      }
    });
  });

  // Run logs: keep the latest lines visible (also after each htmx refresh of the live panel).
  function scrollLogs(root) {
    (root.querySelectorAll ? root.querySelectorAll('pre.runlog') : []).forEach(function (pre) {
      pre.scrollTop = pre.scrollHeight;
    });
  }
  document.addEventListener('DOMContentLoaded', function () { scrollLogs(document); });
  document.addEventListener('htmx:load', function (e) { scrollLogs(e.target); });

  window.UPW = UPW;
})();
