/* ecobasa-map.js — shared OpenLayers utilities
 * Requires: OL v7 must be loaded before any EcoMap function is called.
 * Loaded in base.html so it is available on all pages.
 * Stadia API key is read from data-stadia-key on the <script> tag itself.
 */
(function () {
  'use strict';

  var _stadiaKey = (document.currentScript || document.querySelector('script[data-stadia-key]') || {}).dataset.stadiaKey || '';

  function stadiaUrl(tile, ext) {
    var suffix = _stadiaKey ? '?api_key=' + _stadiaKey : '';
    return 'https://tiles.stadiamaps.com/tiles/' + tile + '/{z}/{x}/{y}.' + (ext || 'png') + suffix;
  }

  // Place names in the page's language (<html lang>): Nominatim gives each place's own otherwise
  var LANGUAGE = document.documentElement.lang || 'en';

  // Where the house number goes before the street ("10 Downing Street"), and where the
  // postcode follows the town ("London SW1A 2AA"); elsewhere "Hauptstraße 5, 14473 Potsdam"
  var NUMBER_FIRST  = ['au', 'ca', 'fr', 'gb', 'ie', 'il', 'in', 'lu', 'nz', 'us', 'za'];
  var POSTCODE_LAST = ['au', 'ca', 'gb', 'ie', 'in', 'nz', 'us'];

  window.EcoMap = {

    // ── Icon rendering ───────────────────────────────────────────────

    // badge: integer codepoint like 0xF007 ( fa-user),
    //        or a JS unicode escape string like ''
    createLayeredIcon(badge, pinColor, badgeColor) {
      badgeColor = badgeColor || '#fcf3e5';
      const canvas = document.createElement('canvas');
      const ctx = canvas.getContext('2d');
      const size = 80;
      canvas.width = canvas.height = size;
      ctx.fillStyle = pinColor;
      ctx.font = '900 60px "' + 'Font Awesome 6 Free' + '"';
      ctx.textAlign = 'center';
      ctx.textBaseline = 'middle';
      ctx.fillText(String.fromCodePoint(0xF041), size / 2, size / 2); //  fa-map-marker pin body
      ctx.fillStyle = badgeColor;
      ctx.font = '900 25px "' + 'Font Awesome 6 Free' + '"';
      ctx.fillText(typeof badge === 'number' ? String.fromCodePoint(badge) : badge, size / 2, size / 2.5);
      return canvas;
    },

    makeIconStyle(badge, pinColor, badgeColor) {
      return new ol.style.Style({
        image: new ol.style.Icon({
          img: this.createLayeredIcon(badge, pinColor, badgeColor),
          imgSize: [80, 80], anchor: [0.5, 0.85], scale: 0.7
        })
      });
    },

    // A place shown only roughly (users/places.py: somewhere in a cell of about 1–2 km):
    // an area instead of a pin, so it doesn't look like an address. Map units grow away
    // from the equator, hence the radius over the cosine.
    makeRoughArea(lon, lat, color) {
      const radius = 1200 / Math.cos(lat * Math.PI / 180);
      const feature = new ol.Feature({ geometry: new ol.geom.Circle(ol.proj.fromLonLat([lon, lat]), radius) });
      color = color || '#da6137';
      feature.setStyle(new ol.style.Style({
        fill: new ol.style.Fill({ color: color + '33' }),
        stroke: new ol.style.Stroke({ color: color, width: 2, lineDash: [6, 6] }),
      }));
      return feature;
    },

    // ── Tour routes ──────────────────────────────────────────────────

    // Routes and their numbered stops from tours:api-routes (GeoJSON in lon/lat). Colour
    // by what the tour is (its line: tour, ride or bicycle), style by state: upcoming
    // solid, idea dashed, past faded; an arrow per leg shows the direction. A stop at a
    // private place is drawn with an area around it once zoomed in, as for a community.
    // Hovering a route lights it up and fades all others; options.onSelect(props,
    // coordinate) is called on a click. Returns { layer, source, setData, highlight, fit }.
    addRouteLayer(map, geojson, options) {
      options = options || {};
      const colors = { tour: '#da6137', ride: '#80143b', bicycle: '#4f5613' };
      // Not repeated in the world copies: the routes are drawn the short way, also beyond
      // 180° (unwrapRoutes), and repeating them cuts those parts off
      const source = new ol.source.Vector({ wrapX: false });
      const format = new ol.format.GeoJSON();
      let lit = null;
      const pins = {};

      // An arrow on each leg; with options.legModes, the leg's vehicle (a codepoint of
      // the route's leg_modes) in its middle and the arrow further on, both above the
      // line (zIndex)
      const arrowStyles = function (line, color, legModes, zIndex) {
        const coords = line.getCoordinates();
        const styles = [];
        const at = legModes ? 0.78 : 0.5;
        for (let i = 0; i < coords.length - 1; i++) {
          const a = coords[i], b = coords[i + 1];
          const angle = Math.atan2(b[1] - a[1], b[0] - a[0]);
          if (legModes && legModes[i]) {
            styles.push(new ol.style.Style({
              geometry: new ol.geom.Point([(a[0] + b[0]) / 2, (a[1] + b[1]) / 2]),
              image: new ol.style.Circle({
                radius: 13,
                fill: new ol.style.Fill({ color: '#fcf3e5' }),
                stroke: new ol.style.Stroke({ color: color, width: 2 }),
              }),
              text: new ol.style.Text({
                text: String.fromCodePoint(legModes[i]), font: '900 13px "Font Awesome 6 Free"',
                fill: new ol.style.Fill({ color: color }),
              }),
              zIndex: zIndex + 1,
            }));
          }
          styles.push(new ol.style.Style({
            geometry: new ol.geom.Point([a[0] + (b[0] - a[0]) * at, a[1] + (b[1] - a[1]) * at]),
            image: new ol.style.RegularShape({
              points: 3, radius: 7, rotation: Math.PI / 2 - angle, rotateWithView: true,
              fill: new ol.style.Fill({ color: color }),
              stroke: new ol.style.Stroke({ color: '#fcf3e5', width: 1 }),
            }),
            zIndex: zIndex,
          }));
        }
        return styles;
      };

      // A gift taken along: a thin dashed brown arc from where it is picked up to where
      // it is handed over, a small gift in its middle (solid once handed over). Only of
      // the lit tour, unless options.deliveriesAlways (the tour's own page)
      const deliveryStyle = function (feature) {
        if (!options.deliveriesAlways && feature.get('slug') !== lit) return null;
        const coords = feature.getGeometry().getCoordinates();
        const middle = coords[Math.floor(coords.length / 2)];
        const done = feature.get('state') === 'handed_over';
        return [
          new ol.style.Style({
            stroke: new ol.style.Stroke({ color: '#452912', width: 1.5, lineDash: done ? undefined : [4, 4] }),
            zIndex: 3,
          }),
          new ol.style.Style({
            geometry: new ol.geom.Point(middle),
            image: new ol.style.Circle({
              radius: 8,
              fill: new ol.style.Fill({ color: '#fcf3e5' }),
              stroke: new ol.style.Stroke({ color: '#452912', width: 1.5 }),
            }),
            text: new ol.style.Text({
              text: String.fromCodePoint(0xF06B), font: '900 8px "Font Awesome 6 Free"',
              fill: new ol.style.Fill({ color: '#452912' }),
            }),
            zIndex: 4,
          }),
        ];
      };

      const style = function (feature, resolution) {
        if (feature.get('kind') === 'delivery') return deliveryStyle(feature);
        const state = feature.get('state');
        const isLit = lit && feature.get('slug') === lit;
        const isDim = lit && !isLit;
        const color = colors[feature.get('line')] || colors.tour;
        if (feature.get('kind') === 'route') {
          const faded = isDim ? color + '33' : (state === 'past' && !isLit ? color + '80' : color);
          return [new ol.style.Style({
            stroke: new ol.style.Stroke({
              color: faded,
              width: isLit ? 6 : 4,
              lineDash: state === 'idea' ? [10, 8] : undefined,
            }),
            zIndex: isLit ? 10 : 1,
          })].concat(isDim ? [] : arrowStyles(feature.getGeometry(), color, options.legModes ? feature.get('leg_modes') : null, isLit ? 11 : 3));
        }
        // The stops of other tours than the lit one only faintly
        if (isDim) {
          return new ol.style.Style({
            image: new ol.style.Circle({ radius: 5, fill: new ol.style.Fill({ color: color + '33' }) }),
          });
        }
        const styles = [];
        if (feature.get('rough') && resolution < 40) {
          const center = feature.getGeometry().getCoordinates();
          const lat = ol.proj.toLonLat(center)[1];
          styles.push(new ol.style.Style({
            geometry: new ol.geom.Circle(center, 1200 / Math.cos(lat * Math.PI / 180)),
            fill: new ol.style.Fill({ color: color + '33' }),
            stroke: new ol.style.Stroke({ color: color, width: 2, lineDash: [6, 6] }),
          }));
        }
        if (feature.get('icon')) {
          // A pin with what the stop is (community by type, event by kind, another place;
          // a bus for an idea at its organiser's rough home), its number in a badge at its tip (not at the top
          // right, where it would look like a cluster's count)
          const pinKey = feature.get('icon') + feature.get('color');
          if (!pins[pinKey]) pins[pinKey] = EcoMap.createLayeredIcon(feature.get('icon'), feature.get('color'));
          styles.push(new ol.style.Style({
            image: new ol.style.Icon({ img: pins[pinKey], imgSize: [80, 80], anchor: [0.5, 0.85], scale: isLit ? 0.8 : 0.65 }),
            zIndex: isLit ? 12 : 5,
          }));
          // A single stop needs no number
          if (feature.get('number') && feature.get('stop_count') !== 1) {
            styles.push(new ol.style.Style({
              image: new ol.style.Circle({
                radius: isLit ? 9 : 8,
                fill: new ol.style.Fill({ color: color }),
                stroke: new ol.style.Stroke({ color: '#fcf3e5', width: 2 }),
              }),
              text: new ol.style.Text({
                text: String(feature.get('number')), font: 'bold 10px Lato, sans-serif',
                fill: new ol.style.Fill({ color: '#fcf3e5' }),
              }),
              zIndex: isLit ? 13 : 6,
            }));
          }
          return styles;
        }
        styles.push(new ol.style.Style({
          image: new ol.style.Circle({
            radius: isLit ? 12 : 10,
            fill: new ol.style.Fill({ color: color }),
            stroke: new ol.style.Stroke({ color: '#fcf3e5', width: 2 }),
          }),
          text: new ol.style.Text({
            text: String(feature.get('number')), font: 'bold 11px Lato, sans-serif',
            fill: new ol.style.Fill({ color: '#fcf3e5' }),
          }),
          zIndex: isLit ? 12 : 5,
        }));
        return styles;
      };

      // Drawn again while panning and zooming, so no part of a route goes missing meanwhile
      const layer = new ol.layer.Vector({ source: source, style: style, zIndex: 5, updateWhileAnimating: true, updateWhileInteracting: true });
      map.addLayer(layer);

      const setData = function (data) {
        source.clear();
        const features = format.readFeatures(data || { type: 'FeatureCollection', features: [] }, {
          dataProjection: 'EPSG:4326', featureProjection: 'EPSG:3857',
        });
        EcoMap.unwrapRoutes(features);
        source.addFeatures(features);
      };
      const highlight = function (slug) {
        if (lit === slug) return;
        lit = slug || null;
        layer.changed();
      };
      const fit = function (padding) {
        const extent = source.getExtent();
        if (!source.getFeatures().length || !extent.every(isFinite)) return false;
        map.getView().fit(extent, { padding: padding || [40, 40, 40, 40], maxZoom: 11 });
        return true;
      };

      const featureAt = function (pixel) {
        return map.forEachFeatureAtPixel(pixel, f => f, { layerFilter: l => l === layer, hitTolerance: 5 });
      };
      map.on('pointermove', function (e) {
        if (e.dragging) return;
        const feature = featureAt(e.pixel);
        map.getTargetElement().style.cursor = feature ? 'pointer' : '';
        if (options.hover !== false) highlight(feature ? feature.get('slug') : null);
        if (options.onHover) options.onHover(feature ? feature.get('slug') : null);
      });
      map.on('singleclick', function (e) {
        const feature = featureAt(e.pixel);
        if (options.onSelect) options.onSelect(feature ? feature.getProperties() : null, e.coordinate);
      });

      setData(geojson);
      return { layer, source, setData, highlight, fit };
    },

    // Each route the short way, over the date line where that is shorter (California to
    // Japan across the Pacific, not around the world): every point of the line no more
    // than half a world from the one before, beyond 180° where needed, and the tour's
    // stops moved to the world copy of their point of the line. The map shows the world
    // again on both sides, so they are at the right place there.
    unwrapRoutes(features) {
      const world = 2 * 20037508.342789244;
      const near = (x, ref) => x + Math.round((ref - x) / world) * world;
      features.filter(f => f.get('kind') === 'route').forEach(function (route) {
        const coords = route.getGeometry().getCoordinates();
        for (let i = 1; i < coords.length; i++) coords[i][0] = near(coords[i][0], coords[i - 1][0]);
        route.getGeometry().setCoordinates(coords);
        const stops = features.filter(f => f.get('kind') === 'stop' && f.get('slug') === route.get('slug'))
          .sort((a, b) => a.get('number') - b.get('number'));
        stops.forEach(function (stop, i) {
          if (!coords[i]) return;
          const point = stop.getGeometry().getCoordinates();
          stop.getGeometry().setCoordinates([near(point[0], coords[i][0]), point[1]]);
        });
      });
    },

    // ── Base tile layers ─────────────────────────────────────────────

    buildBaseLayers() {
      const wc = new ol.layer.Tile({
        visible: false,
        source: new ol.source.XYZ({ url: stadiaUrl('stamen_watercolor', 'jpg'), crossOrigin: 'anonymous' })
      });
      const toner = new ol.layer.Tile({
        visible: false, opacity: 0.35,
        source: new ol.source.XYZ({ url: stadiaUrl('stamen_toner_lite'), crossOrigin: 'anonymous' })
      });
      const sat = new ol.layer.Tile({
        visible: false,
        source: new ol.source.XYZ({
          url: 'https://mt{0-3}.google.com/vt/lyrs=s,h&x={x}&y={y}&z={z}',
          attributions: '&copy; Google', maxZoom: 20, crossOrigin: 'anonymous'
        })
      });
      const osm = new ol.layer.Tile({
        visible: false,
        source: new ol.source.OSM({ url: 'https://tile.openstreetmap.org/{z}/{x}/{y}.png', crossOrigin: 'anonymous' })
      });
      const groups = { ecobasa: [wc, toner], satellite: [sat], osm: [osm] };
      const all = [wc, toner, sat, osm];
      const setBaseLayer = (key) => {
        Object.entries(groups).forEach(function (entry) {
          entry[1].forEach(function (l) {
            const on = entry[0] === key;
            l.setVisible(on);
            l.setZIndex(on ? 0 : -1);
          });
        });
      };
      return { wc, toner, sat, osm, all, groups, setBaseLayer };
    },

    // ── Layer toggle control ─────────────────────────────────────────

    // Returns the menu element so caller can bind setBaseLayer to radio changes.
    buildLayerToggle(map, groupName, trans) {
      trans = Object.assign({ title: 'Map style', ecobasa: 'ecobasa', satellite: 'Satellite', osm: 'OSM' }, trans || {});
      const wrap = document.createElement('div');
      wrap.className = 'absolute top-2.5 right-2.5';
      const btn = document.createElement('button');
      btn.type = 'button';
      btn.className = 'flex items-center justify-center w-12 h-12 rounded-md bg-primary bg-opacity-80 text-secondary shadow-lg border border-red backdrop-blur';
      btn.innerHTML = '<i class="fa fa-layer-group text-lg"></i>';
      const menu = document.createElement('div');
      menu.className = 'hidden absolute right-0 w-44 bg-primary text-secondary bg-opacity-80 backdrop-blur rounded-lg shadow-xl border border-red py-2';
      menu.innerHTML =
        '<div class="px-3 pb-1 text-xs font-semibold uppercase">' + trans.title + '</div>' +
        '<ul class="list-none m-0 text-sm space-y-1 px-2">' +
          '<li><label class="dropdown-item hover:bg-opacity-10 hover:text-secondary"><input type="radio" name="' + groupName + '" value="ecobasa" class="form-radio light mr-2" checked><span>' + trans.ecobasa + '</span></label></li>' +
          '<li><label class="dropdown-item hover:bg-opacity-10 hover:text-secondary"><input type="radio" name="' + groupName + '" value="satellite" class="form-radio light mr-2"><span>' + trans.satellite + '</span></label></li>' +
          '<li><label class="dropdown-item hover:bg-opacity-10 hover:text-secondary"><input type="radio" name="' + groupName + '" value="osm" class="form-radio light mr-2"><span>' + trans.osm + '</span></label></li>' +
        '</ul>';
      wrap.appendChild(btn);
      wrap.appendChild(menu);
      map.getViewport().appendChild(wrap);
      const show = function () { menu.classList.remove('hidden'); btn.classList.add('hidden'); };
      const hide = function () { menu.classList.add('hidden'); btn.classList.remove('hidden'); };
      btn.addEventListener('mouseenter', show);
      btn.addEventListener('click', function (e) { e.stopPropagation(); show(); });
      menu.addEventListener('mouseleave', hide);
      document.addEventListener('click', function (e) { if (!wrap.contains(e.target)) hide(); });
      return menu;
    },

    // ── Geocoding ────────────────────────────────────────────────────

    // Show a Nominatim result's area (its boundingbox: south, north, west, east), so a
    // country fits on the screen and a village comes close. False without one.
    fitPlace(map, boundingbox, done) {
      const box = (boundingbox || []).map(parseFloat);
      if (box.length !== 4 || !box.every(isFinite)) return false;
      const extent = ol.proj.transformExtent([box[2], box[0], box[3], box[1]], 'EPSG:4326', 'EPSG:3857');
      map.getView().fit(extent, { padding: [80, 80, 80, 80], maxZoom: 12, duration: 800, callback: done });
      return true;
    },

    async reverseGeocode(lon, lat) {
      try {
        const r = await fetch('https://nominatim.openstreetmap.org/reverse?format=json&lat=' + lat + '&lon=' + lon + '&addressdetails=1&accept-language=' + LANGUAGE);
        return await r.json();
      } catch (e) { return null; }
    },

    // A Nominatim result as you'd write it on a letter: "Hauptstraße 5, 14473 Potsdam,
    // Deutschland" instead of every admin level OSM knows.
    formatAddress(geo) {
      const a = (geo && geo.address) || {};
      const cc = (a.country_code || '').toLowerCase();
      const city = a.city || a.town || a.village || a.hamlet || a.municipality || '';
      const region = a.state || a.region || a.county || '';
      let parts;
      if (a.road) {
        const street = NUMBER_FIRST.includes(cc)
          ? [a.house_number, a.road].filter(Boolean).join(' ')
          : [a.road, a.house_number].filter(Boolean).join(' ');
        const cityLine = POSTCODE_LAST.includes(cc)
          ? [city, a.postcode].filter(Boolean).join(' ')
          : [a.postcode, city].filter(Boolean).join(' ');
        parts = [street, cityLine, a.country];
      } else if (city) {
        parts = [city, region, a.country];
      } else {
        parts = [region, a.country];
      }
      parts = parts.filter(Boolean);
      return parts.length ? parts.join(', ') : ((geo && geo.display_name) || '');
    },

    applyGeoToForm(geo, inputs) {
      inputs = inputs || {};
      if (!geo || !geo.address) return;
      if (geo.address.country_code && inputs.countryInput) {
        inputs.countryInput.value = geo.address.country_code.toUpperCase();
        window.dispatchEvent(new CustomEvent('location-country'));
      }
      const label = this.formatAddress(geo);
      if (label && inputs.nameInput) inputs.nameInput.value = label;
    },

    // ── Location picker widget ───────────────────────────────────────

    initLocationPicker(cfg) {
      const badge     = cfg.badge !== undefined ? cfg.badge : 0xF007; //  fa-user
      const pinColor  = cfg.pinColor || '#da6137';
      const groupName = cfg.groupName || 'loc-layer';
      const zoom      = cfg.zoom || 12;
      const self      = this;

      const vectorSource = new ol.source.Vector();
      const feature = new ol.Feature();
      vectorSource.addFeature(feature);

      const vectorLayer = new ol.layer.Vector({
        source: vectorSource,
        style: this.makeIconStyle(badge, pinColor),
        zIndex: 20
      });

      // On a map of the page's own (cfg.map, e.g. the tour planner's), which has its base
      // layers already; otherwise on one of its own in cfg.mapTarget
      let map = cfg.map, layers = null;
      if (map) {
        map.addLayer(vectorLayer);
      } else {
        layers = this.buildBaseLayers();
        map = new ol.Map({
          target: cfg.mapTarget,
          layers: layers.all.concat([vectorLayer]),
          view: new ol.View({ center: ol.proj.fromLonLat([0, 20]), zoom: 2, maxZoom: 18 })
        });
        layers.setBaseLayer('ecobasa');
        const menu = this.buildLayerToggle(map, groupName, cfg.layerTrans);
        menu.querySelectorAll('input').forEach(function (r) {
          r.addEventListener('change', function (e) { if (e.target.checked) layers.setBaseLayer(e.target.value); });
        });
      }

      const setPoint = function (lon, lat, opts) {
        opts = opts || {};
        const coords = ol.proj.fromLonLat([parseFloat(lon), parseFloat(lat)]);
        feature.setGeometry(new ol.geom.Point(coords));
        if (!opts.skipZoom) map.getView().animate({ center: coords, zoom: zoom });
        if (cfg.locationInput) cfg.locationInput.value = 'POINT (' + lon + ' ' + lat + ')';
        if (opts.label && cfg.nameInput) cfg.nameInput.value = opts.label;
        if (opts.country && cfg.countryInput) cfg.countryInput.value = opts.country;
        // E.g. the listing form shows "show this place exactly" once it has a place of its own
        window.dispatchEvent(new CustomEvent('location-set'));
      };

      if (cfg.setPointFn) {
        window[cfg.setPointFn] = function (lon, lat, label, country) {
          setPoint(lon, lat, { label: label, country: country || '' });
        };
        window[cfg.setPointFn + '_clear'] = function () {
          feature.setGeometry(null);
          if (cfg.locationInput) cfg.locationInput.value = '';
          window.dispatchEvent(new CustomEvent('location-cleared'));
        };
      }

      // A map that does more with a click (cfg.clickToSet false) calls setPoint itself
      if (cfg.clickToSet !== false) {
        map.on('click', async function (evt) {
          const lonlat = ol.proj.toLonLat(evt.coordinate);
          setPoint(lonlat[0], lonlat[1], { skipZoom: true });
          self.applyGeoToForm(await self.reverseGeocode(lonlat[0], lonlat[1]), cfg);
        });
      }

      const modify = new ol.interaction.Modify({ source: vectorSource });
      modify.on('modifyend', async function () {
        const geom = feature.getGeometry();
        if (!geom) return;
        const lonlat = ol.proj.toLonLat(geom.getCoordinates());
        setPoint(lonlat[0], lonlat[1], { skipZoom: true });
        self.applyGeoToForm(await self.reverseGeocode(lonlat[0], lonlat[1]), cfg);
      });
      map.addInteraction(modify);

      if (cfg.existingWkt) {
        const m = cfg.existingWkt.match(/POINT\s*\(\s*([\d.\-]+)\s+([\d.\-]+)\s*\)/i);
        if (m) setPoint(parseFloat(m[1]), parseFloat(m[2]));
      }

      if (cfg.locateFn) {
        window[cfg.locateFn] = function () {
          if (!navigator.geolocation) return;
          navigator.geolocation.getCurrentPosition(async function (pos) {
            setPoint(pos.coords.longitude, pos.coords.latitude);
            self.applyGeoToForm(await self.reverseGeocode(pos.coords.longitude, pos.coords.latitude), cfg);
          });
        };
      }

      return { map, setPoint, vectorLayer, feature, layers };
    },

    // ── Alpine.js location search dropdown ──────────────────────────

    // Usage in template: x-data="EcoMap.locationDropdown('setUserPoint')"
    locationDropdown(setPointFn) {
      return {
        results: [], open: false, loading: false,
        async onInput(query) {
          const term = (query || '').trim();
          if (!term) {
            this.results = []; this.open = false;
            if (window[setPointFn + '_clear']) window[setPointFn + '_clear']();
            return;
          }
          this.loading = true;
          try {
            const r = await fetch('https://nominatim.openstreetmap.org/search?format=json&addressdetails=1&accept-language=' + LANGUAGE + '&q=' + encodeURIComponent(term));
            const data = await r.json();
            this.results = data.slice(0, 5).map(function (res) {
              return Object.assign({}, res, { label: EcoMap.formatAddress(res) });
            });
            this.open = this.results.length > 0;
          } catch (e) { this.results = []; this.open = false; }
          finally { this.loading = false; }
        },
        onSelect(res) {
          const lon = parseFloat(res.lon), lat = parseFloat(res.lat);
          const country = (res.address && res.address.country_code) ? res.address.country_code.toUpperCase() : '';
          if (Number.isFinite(lon) && Number.isFinite(lat) && window[setPointFn]) {
            window[setPointFn](lon, lat, res.label || '', country);
          }
          this.results = []; this.open = false;
        }
      };
    }
  };
})();
