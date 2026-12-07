const $ = s => document.querySelector(s);
let selected, offset = 0, search = '', toastTimer, gameOnline = false;
const esc = s => String(s ?? '').replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
async function api(url, options = {}) {
  const response = await fetch(url, {headers: {'Content-Type':'application/json'}, ...options});
  if (!response.ok) { let data; try { data = await response.json(); } catch { data = {}; } throw new Error(typeof data.detail === 'string' ? data.detail : 'Something went wrong'); }
  return response.status === 204 ? null : response.json();
}
function toast(message) { const el = $('#toast'); el.textContent = message; el.classList.add('show'); clearTimeout(toastTimer); toastTimer = setTimeout(() => el.classList.remove('show'), 3500); }
async function loadSongs(append = false) {
  if (!append) { offset = 0; $('#results').innerHTML = '<div class="empty">Searching the songbook…</div>'; }
  try {
    const songs = await api(`/api/songs?search=${encodeURIComponent(search)}&offset=${offset}`);
    if (!append) $('#results').innerHTML = '';
    if (!songs.length && !append) $('#results').innerHTML = '<div class="empty">No songs found. Try another search.</div>';
    for (const song of songs) {
      const row = document.createElement('div'); row.className = 'result';
      row.innerHTML = `<div class="song-icon">♫</div><div class="result-info"><strong>${esc(song.title)}</strong><div class="muted">${esc(song.artist)}</div><div class="song-status">${esc(song.download_status || 'Status unavailable')}${song.is_downloaded ? ' · Audio + lyrics available' : ''}</div></div><button class="action download" type="button">${song.is_downloaded ? 'Downloaded' : 'Download'}</button>${gameOnline ? '<button class="action request" type="button">+ Request</button>' : ''}`;
      row.querySelector('.download').onclick = async e => { e.target.disabled = true; try { const result = await api(`/api/songs/${song.song_id}/download`, {method:'POST'}); toast(result.is_downloaded ? 'Song is already downloaded' : 'Download queued in USDB Syncer'); } catch(err) { toast(err.message); } finally { e.target.disabled = false; } };
      if (gameOnline) row.querySelector('.request').onclick = () => { selected = song; $('#chosen-title').textContent = song.title; $('#chosen-artist').textContent = song.artist; $('#name').value = localStorage.getItem('usdx-name') || ''; $('#form-error').textContent = ''; $('#request-dialog').showModal(); };
      $('#results').append(row);
    }
    offset += songs.length; $('#more').hidden = songs.length < 30;
  } catch(err) { if (!append) $('#results').innerHTML = `<div class="empty">${esc(err.message)}</div>`; else toast(err.message); }
}
async function refresh() {
  try {
    const state = await api('/api/status');
    const entries = state.online ? await api('/api/queue') : [];
    const previousGameOnline = gameOnline; gameOnline = Boolean(state.online); document.querySelector('.now').hidden = !gameOnline; document.querySelector('aside').hidden = !gameOnline; if (previousGameOnline !== gameOnline) { if (!gameOnline) document.querySelectorAll('.request').forEach(button => button.remove()); loadSongs(); }
    $('#connection').classList.toggle('online', state.online); $('#connection').innerHTML = `<i></i>${state.online ? 'Game connected' : 'Search / download mode'}`;
    $('#mode-label').textContent = state.online ? 'LIVE MODE' : 'SEARCH / DOWNLOAD MODE';
    $('#now-title').textContent = state.online ? (state.title || 'Nothing playing yet') : 'Search and download songs ahead of time'; $('#now-artist').textContent = state.online ? (state.artist || 'Pick a song to get started') : 'Song requests become available when USDX is running.'; $('#now-state').textContent = state.state.toUpperCase();
    $('#playlist-note').textContent = state.playlist_error || (state.online ? "Ready requests appear in USDX's queue playlist. Playback options are saved for later." : 'Search and download songs while USDX is offline; requesting is available when the game is running.');
    $('#count').textContent = entries.length; const queue = $('#queue'); queue.innerHTML = '';
    if (!entries.length) queue.innerHTML = '<div class="empty">The queue is empty.<br>Be the first to request a song!</div>';
    entries.forEach((item, index) => { const el = document.createElement('div'); el.className = 'queue-item'; const status = item.state === 'ready' ? (item.playlist_message || (item.playlist_status === 'synced' ? 'In USDX playlist' : 'Waiting for playlist')) : (item.message || item.state); el.innerHTML = `<span class="queue-index">${String(index + 1).padStart(2,'0')}</span><div class="queue-info"><strong>${esc(item.title)}</strong><div class="muted">${esc(item.artist)} · ${esc(item.requester)}</div><div class="queue-state">${esc(status)}</div></div><button class="remove" type="button" aria-label="Remove request">×</button>`; el.querySelector('button').onclick = async () => { try { await api(`/api/queue/${item.id}`, {method:'DELETE'}); refresh(); } catch(err) { toast(err.message); } }; queue.append(el); });
  } catch(err) { gameOnline = false; document.querySelector('.now').hidden = true; document.querySelector('aside').hidden = true; $('#connection').classList.remove('online'); $('#connection').innerHTML = '<i></i>Service unavailable'; }
}
$('#search-form').onsubmit = e => { e.preventDefault(); search = $('#search').value.trim(); loadSongs(); };
$('#more').onclick = () => loadSongs(true); $('#close').onclick = () => $('#request-dialog').close();
$('#request-form').onsubmit = async e => { e.preventDefault(); const button = e.submitter; button.disabled = true; $('#form-error').textContent = ''; try { const name = $('#name').value.trim(); await api('/api/queue', {method:'POST', body:JSON.stringify({song_id:selected.song_id, requester:name || null, lyrics:$('#lyrics').checked, vocals:$('#vocals').checked})}); if (name) localStorage.setItem('usdx-name', name); $('#request-dialog').close(); toast('Added to the queue'); refresh(); } catch(err) { $('#form-error').textContent = err.message; } finally { button.disabled = false; } };
refresh(); setInterval(refresh, 3000); loadSongs();
