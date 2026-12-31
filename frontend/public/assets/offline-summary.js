(function () {
  var TEXT = {
    en: {
      title: 'You are offline',
      subtitle: 'Connection is unavailable. Open saved playlists to play tracks that were already cached on this device.',
      libraryLink: 'Open saved playlists',
      retryBtn: 'Try again',
      hint: 'When internet is back, SoundWave will resume sync automatically.',
      summaryTitle: 'Cached tracks available offline',
      summaryChecking: 'Checking offline library...',
      summaryEmpty: 'No cached tracks were found yet.',
      summaryStats: '{{tracks}} {{trackLabel}} · {{playlists}} {{playlistLabel}}',
      tracks: ['track', 'tracks'], playlists: ['playlist', 'playlists'],
      unknown: 'Could not verify saved tracks on this device.',
      summaryMore: '{{count}} more...'
    },
    ro: {
      title: 'Esti offline',
      subtitle: 'Conexiunea nu este disponibila. Deschide listele salvate pentru a reda piesele deja salvate pe acest dispozitiv.',
      libraryLink: 'Deschide listele salvate',
      retryBtn: 'Incearca din nou',
      hint: 'Cand internetul revine, SoundWave va relua sincronizarea automat.',
      summaryTitle: 'Piese disponibile offline',
      summaryChecking: 'Verific biblioteca offline...',
      summaryEmpty: 'Nu au fost gasite inca piese in cache.',
      summaryStats: '{{tracks}} {{trackLabel}} · {{playlists}} {{playlistLabel}}',
      tracks: ['piesă', 'piese'], playlists: ['listă', 'liste'],
      unknown: 'Nu am putut verifica piesele salvate pe acest dispozitiv.',
      summaryMore: 'Inca {{count}}...'
    }
  };

  function resolveLang() {
    var fromLocalStorage = null;
    try {
      fromLocalStorage = localStorage.getItem('soundwave_language');
    } catch (e) {
      // ignore storage access errors
    }

    var raw = (fromLocalStorage || navigator.language || 'en').toLowerCase();
    if (raw.indexOf('ro') === 0) return 'ro';
    return 'en';
  }

  function translate(template, data) {
    return template
      .replace('{{tracks}}', String(data.tracks || 0))
      .replace('{{playlists}}', String(data.playlists || 0))
      .replace('{{count}}', String(data.count || 0));
  }

  function setText(lang) {
    var t = TEXT[lang] || TEXT.en;
    document.documentElement.lang = lang;
    document.getElementById('title').textContent = t.title;
    document.getElementById('subtitle').textContent = t.subtitle;
    document.getElementById('libraryLink').textContent = t.libraryLink;
    document.getElementById('retryBtn').textContent = t.retryBtn;
    document.getElementById('hint').textContent = t.hint;
    document.getElementById('summaryTitle').textContent = t.summaryTitle;
    document.getElementById('summaryStats').textContent = t.summaryChecking;
    document.getElementById('summaryEmpty').textContent = t.summaryEmpty;
  }

  async function readOfflineSummary(lang) {
    var t = TEXT[lang] || TEXT.en;
    var summaryStats = document.getElementById('summaryStats');
    var summaryList = document.getElementById('summaryList');
    var summaryEmpty = document.getElementById('summaryEmpty');

    function unavailable() {
      summaryStats.textContent = t.unknown;
      summaryList.replaceChildren();
      summaryEmpty.hidden = true;
    }

    function currentOwner() {
      if (localStorage.getItem('soundwave_pending_logout') ||
          document.cookie.split('; ').some(part => part.startsWith('soundwave_pending_logout='))) return null;
      return localStorage.getItem('soundwave_data_owner');
    }

    try {
      const owner = currentOwner();
      if (!owner || !window.indexedDB || !window.caches) return unavailable();
      window.addEventListener('storage', event => {
        if (!event.key || ['soundwave_data_owner', 'soundwave_pending_logout'].includes(event.key)) unavailable();
      });
      window.addEventListener('pageshow', event => {
        if (event.persisted) location.reload();
      });
      var playlists = await new Promise(function (resolve, reject) {
        var req = indexedDB.open('soundwave-offline');
        req.onerror = function () { reject(req.error || new Error('indexeddb open failed')); };
        req.onsuccess = function () {
          var db = req.result;
          if (!db.objectStoreNames.contains('playlists')) {
            db.close();
            resolve([]);
            return;
          }

          var tx = db.transaction('playlists', 'readonly');
          var store = tx.objectStore('playlists');
          var getAllReq = store.getAll();
          getAllReq.onerror = function () {
            db.close();
            reject(getAllReq.error || new Error('indexeddb read failed'));
          };
          getAllReq.onsuccess = function () {
            var result = Array.isArray(getAllReq.result) ? getAllReq.result : [];
            db.close();
            resolve(result);
          };
        };
      });

      // Match the app's pinned downloads only. Casual streams may be evicted independently.
      const cache = await caches.open('soundwave-audio-v3');
      const pins = new Set((await cache.keys()).map(request => request.url));
      const tracks = new Map();
      let playlistCount = 0;
      for (const playlist of playlists) {
        if (!playlist || playlist.offline === false || !Array.isArray(playlist.items)) continue;
        let playable = false;
        for (const item of playlist.items) {
          const audio = item?.audio;
          const id = audio?.youtube_id;
          if (!id || !pins.has(location.origin + '/api/audio/' + id + '/download/')) continue;
          playable = true;
          tracks.set(id, audio.title || id);
        }
        if (playable) playlistCount++;
      }
      if (owner !== currentOwner()) return unavailable();
      const trackCount = tracks.size;
      summaryStats.textContent = trackCount
        ? translate(t.summaryStats, { tracks: trackCount, playlists: playlistCount })
          .replace('{{trackLabel}}', t.tracks[trackCount === 1 ? 0 : 1])
          .replace('{{playlistLabel}}', t.playlists[playlistCount === 1 ? 0 : 1])
        : t.summaryEmpty;
      const titles = Array.from(tracks.values()).slice(0, 5);
      if (titles.length > 0) {
        summaryList.replaceChildren();
        titles.forEach(function (title) {
          var li = document.createElement('li');
          li.textContent = title;
          summaryList.appendChild(li);
        });

        if (trackCount > titles.length) {
          var liMore = document.createElement('li');
          liMore.textContent = translate(t.summaryMore, {
            count: trackCount - titles.length
          });
          summaryList.appendChild(liMore);
        }
      }
    } catch (err) {
      unavailable();
    }
  }

  document.getElementById('retryBtn').addEventListener('click', () => location.reload());
  var lang = resolveLang();
  setText(lang);
  readOfflineSummary(lang);
})();
