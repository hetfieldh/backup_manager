const $ = (selector) => document.querySelector(selector);
const $$ = (selector) => [...document.querySelectorAll(selector)];

const panels = {
  backups: $('#dashboardPanel'),
  profiles: $('#profilesPanel'),
  history: $('#historyPanel')
};
const backupSetupPanel = $('#backupSetupPanel');
const profileSetupPanel = $('#profileSetupPanel');
const profileSelect = $('#profileSelect');
const profileStatusDot = $('#profileStatusDot');
const presetList = $('#presetList');
const profileList = $('#profileList');
const historyList = $('#historyList');
const sourceRows = $('#sourceRows');
const dialog = $('#pathDialog');
const browserEntries = $('#browserEntries');
const browserPath = $('#browserPath');
const browserMessage = $('#browserMessage');
const browserStatus = $('#browserStatus');
const newFolderButton = $('#newFolderButton');
const newFolderForm = $('#newFolderForm');
const newFolderName = $('#newFolderName');
const showHiddenCheckbox = $('#showHiddenCheckbox');
const hiddenItemsInfo = $('#hiddenItemsInfo');

let profilesCache = [];
let presetsCache = [];
let activeProfileId = localStorage.getItem('backup-active-profile') || '';
let selectedPresetIds = new Set();
let editingPresetId = null;
let editingProfileId = null;
let currentBatchId = null;
let batchActive = false;
let pollTimer = null;
let pickerTarget = null;
let currentBrowserPath = '';
let currentBrowserWritable = false;
let selectedEntry = null;
let showHiddenItems = localStorage.getItem('backup-show-hidden') === 'true';

showHiddenCheckbox.checked = showHiddenItems;

function escapeHtml(value) {
  return String(value ?? '').replace(/[&<>'"]/g, (character) => ({
    '&': '&amp;', '<': '&lt;', '>': '&gt;', "'": '&#39;', '"': '&quot;'
  })[character]);
}

function setMessage(element, text, kind = 'error') {
  element.textContent = text || '';
  element.hidden = !text;
  if (text) element.className = `notice notice-${kind}${element.id === 'browserMessage' ? ' browser-notice' : ''}`;
}

function showGlobalMessage(text, kind = 'error') {
  setMessage($('#globalMessage'), text, kind);
  if (text) window.setTimeout(() => setMessage($('#globalMessage'), ''), 5500);
}

async function requestJson(url, options = {}) {
  let response;
  try {
    response = await fetch(url, options);
  } catch (_) {
    throw new Error('Não foi possível conectar ao serviço local.');
  }
  if (response.status === 204) return {};
  const data = await response.json().catch(() => ({}));
  if (!response.ok) throw new Error(data.error || 'Não foi possível concluir a operação.');
  return data;
}

function formatBytes(bytes) {
  const number = Number(bytes);
  if (!Number.isFinite(number) || number <= 0) return '—';
  const units = ['B', 'KB', 'MB', 'GB', 'TB'];
  let value = number;
  let index = 0;
  while (value >= 1024 && index < units.length - 1) { value /= 1024; index += 1; }
  return `${value.toFixed(value >= 100 ? 0 : value >= 10 ? 1 : 2)} ${units[index]}`;
}

function formatDuration(seconds) {
  const value = Math.max(0, Math.round(Number(seconds) || 0));
  if (value < 60) return `${value}s`;
  const minutes = Math.floor(value / 60);
  if (minutes < 60) return `${minutes}min`;
  return `${Math.floor(minutes / 60)}h ${minutes % 60}min`;
}

function formatDate(value) {
  if (!value) return 'Nunca executado';
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return 'Data indisponível';
  return date.toLocaleString('pt-BR', { dateStyle: 'short', timeStyle: 'short' });
}

function pathBaseName(path) {
  const normalized = String(path || '').replace(/[\\/]+$/, '');
  return normalized.split(/[\\/]/).filter(Boolean).at(-1) || normalized || 'Origem';
}

function modeLabel(mode) {
  return { update: 'Atualizar alterados', skip: 'Manter existentes', overwrite: 'Sempre substituir' }[mode] || mode;
}

function statusLabel(status) {
  return {
    completed: ['Concluído', 'success'],
    completed_with_errors: ['Com alertas', 'warning'],
    cancelled: ['Cancelado', 'warning'],
    failed: ['Falhou', 'error']
  }[status] || ['Nunca executado', ''];
}

function activeProfile() {
  return profilesCache.find((profile) => profile.id === activeProfileId) || null;
}

function setTheme(theme) {
  const normalized = theme === 'dark' ? 'dark' : 'light';
  document.documentElement.dataset.theme = normalized;
  localStorage.setItem('backup-theme', normalized);
}

$('#themeToggle').addEventListener('click', () => {
  setTheme(document.documentElement.dataset.theme === 'dark' ? 'light' : 'dark');
});

function showView(view) {
  backupSetupPanel.hidden = true;
  profileSetupPanel.hidden = true;
  Object.entries(panels).forEach(([name, panel]) => { panel.hidden = name !== view; });
  $$('.nav-button').forEach((button) => button.classList.toggle('active', button.dataset.view === view));
  $('#headerContext').textContent = { backups: 'Backups', profiles: 'Perfis', history: 'Histórico' }[view] || 'Backup';
  if (view === 'history') loadHistory();
  window.scrollTo({ top: 0, behavior: 'smooth' });
}

$$('.nav-button').forEach((button) => button.addEventListener('click', () => showView(button.dataset.view)));

function fillProfileSelects() {
  const previous = activeProfileId;
  profileSelect.innerHTML = '';
  $('#backupProfile').innerHTML = '';

  if (!profilesCache.length) {
    profileSelect.innerHTML = '<option value="">Nenhum perfil</option>';
    $('#backupProfile').innerHTML = '<option value="">Nenhum perfil</option>';
    profileSelect.disabled = true;
    activeProfileId = '';
    localStorage.removeItem('backup-active-profile');
    return;
  }

  profilesCache.forEach((profile) => {
    const suffix = profile.available && profile.writable ? '' : ' · desconectado';
    const option = new Option(`${profile.name}${suffix}`, profile.id);
    profileSelect.add(option);
    $('#backupProfile').add(new Option(profile.name, profile.id));
  });
  profileSelect.disabled = false;

  if (!profilesCache.some((profile) => profile.id === previous)) activeProfileId = profilesCache[0].id;
  profileSelect.value = activeProfileId;
  $('#backupProfile').value = activeProfileId;
  localStorage.setItem('backup-active-profile', activeProfileId);
}

function renderActiveProfile() {
  const profile = activeProfile();
  const noProfiles = profilesCache.length === 0;
  $('#noProfileState').hidden = !noProfiles;
  $('#presetList').hidden = noProfiles;
  $('#selectionToolbar').hidden = noProfiles || presetsCache.length === 0;

  if (!profile) {
    profileStatusDot.className = 'status-dot muted';
    $('#profileSummary').textContent = 'Crie um perfil para começar.';
    $('#openNewBackupButton').disabled = true;
    $('#executeAllButton').disabled = true;
    return;
  }

  const ready = profile.available && profile.writable;
  profileStatusDot.className = `status-dot ${ready ? '' : 'offline'}`;
  $('#profileSummary').textContent = ready
    ? `${profile.resolved_path} · ${formatBytes(profile.free_bytes)} livres`
    : 'Destino desconectado ou não reconhecido';
  $('#openNewBackupButton').disabled = batchActive || !ready;
  $('#executeAllButton').disabled = batchActive || !ready || presetsCache.length === 0;
}

async function loadProfiles() {
  try {
    const data = await requestJson('/api/profiles');
    profilesCache = data.profiles || [];
    fillProfileSelects();
    renderProfiles();
    renderActiveProfile();
    return profilesCache;
  } catch (error) {
    showGlobalMessage(error.message);
    return [];
  }
}

profileSelect.addEventListener('change', async () => {
  activeProfileId = profileSelect.value;
  localStorage.setItem('backup-active-profile', activeProfileId);
  selectedPresetIds.clear();
  renderActiveProfile();
  await loadPresets();
  if (!$('#historyPanel').hidden) await loadHistory();
});

function renderProfiles() {
  profileList.innerHTML = '';
  $('#emptyProfiles').hidden = profilesCache.length > 0;
  profilesCache.forEach((profile) => {
    const ready = profile.available && profile.writable;
    const card = document.createElement('article');
    card.className = 'profile-card';
    card.innerHTML = `
      <div class="profile-card-main">
        <div class="profile-card-title"><span class="availability-dot ${ready ? '' : 'unavailable'}"></span><h3>${escapeHtml(profile.name)}</h3></div>
        <code title="${escapeHtml(profile.resolved_path || profile.target_path)}">${escapeHtml(profile.resolved_path || profile.target_path)}</code>
        <small>${profile.backup_count} backup(s) · ${ready ? `${formatBytes(profile.free_bytes)} livres` : 'desconectado'}</small>
      </div>
      <div class="profile-card-actions">
        <button class="button button-secondary button-small use-profile" type="button">Usar</button>
        <button class="button button-secondary button-small edit-profile" type="button">Editar</button>
        <button class="button button-danger button-small delete-profile" type="button">Excluir</button>
      </div>`;
    card.querySelector('.use-profile').addEventListener('click', async () => {
      activeProfileId = profile.id;
      localStorage.setItem('backup-active-profile', profile.id);
      profileSelect.value = profile.id;
      await loadPresets();
      renderActiveProfile();
      showView('backups');
    });
    card.querySelector('.edit-profile').addEventListener('click', () => openProfileSetup(profile));
    card.querySelector('.delete-profile').addEventListener('click', async () => {
      if (batchActive) return;
      const warning = profile.backup_count
        ? `Excluir “${profile.name}” e seus ${profile.backup_count} backup(s)?`
        : `Excluir o perfil “${profile.name}”?`;
      if (!window.confirm(warning)) return;
      try {
        await requestJson(`/api/profiles/${profile.id}`, { method: 'DELETE' });
        if (activeProfileId === profile.id) activeProfileId = '';
        await loadProfiles();
        await loadPresets();
        showGlobalMessage('Perfil excluído.', 'success');
      } catch (error) { showGlobalMessage(error.message); }
    });
    profileList.appendChild(card);
  });
}

function openProfileSetup(profile = null) {
  Object.values(panels).forEach((panel) => { panel.hidden = true; });
  backupSetupPanel.hidden = true;
  profileSetupPanel.hidden = false;
  editingProfileId = profile?.id || null;
  $('#profileSetupTitle').textContent = profile ? 'Editar perfil' : 'Novo perfil';
  $('#profileName').value = profile?.name || '';
  $('#profileDestination').value = profile?.resolved_path || profile?.target_path || '';
  setMessage($('#profileFormError'), '');
  $('#headerContext').textContent = profile ? 'Editar perfil' : 'Novo perfil';
  window.scrollTo({ top: 0, behavior: 'smooth' });
}

function closeProfileSetup() {
  editingProfileId = null;
  $('#profileForm').reset();
  showView(profilesCache.length ? 'profiles' : 'backups');
}

$('#quickNewProfileButton').addEventListener('click', () => openProfileSetup());
$('#openNewProfileButton').addEventListener('click', () => openProfileSetup());
$('#firstProfileButton').addEventListener('click', () => openProfileSetup());
$('#cancelProfileSetupButton').addEventListener('click', closeProfileSetup);
$('#selectProfileDestinationButton').addEventListener('click', () => openPathPicker('profileDestination'));

$('#profileForm').addEventListener('submit', async (event) => {
  event.preventDefault();
  setMessage($('#profileFormError'), '');
  const payload = {
    name: $('#profileName').value.trim(),
    destination: $('#profileDestination').value.trim()
  };
  if (!payload.name || !payload.destination) {
    setMessage($('#profileFormError'), 'Informe o nome e o destino.', 'error');
    return;
  }
  const button = $('#saveProfileButton');
  button.disabled = true;
  button.textContent = 'Salvando...';
  try {
    const wasEditing = Boolean(editingProfileId);
    const url = editingProfileId ? `/api/profiles/${editingProfileId}` : '/api/profiles';
    const method = editingProfileId ? 'PUT' : 'POST';
    const saved = await requestJson(url, {
      method,
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(payload)
    });
    activeProfileId = saved.id;
    localStorage.setItem('backup-active-profile', saved.id);
    await loadProfiles();
    await loadPresets();
    closeProfileSetup();
    showView('backups');
    showGlobalMessage(wasEditing ? 'Perfil atualizado.' : 'Perfil criado.', 'success');
  } catch (error) {
    setMessage($('#profileFormError'), error.message, 'error');
  } finally {
    button.disabled = false;
    button.textContent = 'Salvar';
  }
});

function sourceValues() {
  return $$('.source-path-input').map((input) => input.value.trim()).filter(Boolean);
}

function updateSourceRows() {
  const rows = $$('.source-row');
  rows.forEach((row, index) => {
    row.querySelector('.source-index').textContent = index + 1;
    row.querySelector('.remove-source-button').hidden = rows.length === 1;
  });
  $('#addSourceButton').disabled = rows.length >= 30;
}

function addSourceRow(value = '', focus = false) {
  const row = document.createElement('div');
  row.className = 'source-row';
  row.innerHTML = `
    <span class="source-index"></span>
    <input class="source-path-input" type="text" autocomplete="off" spellcheck="false" placeholder="Arquivo ou pasta" value="${escapeHtml(value)}">
    <button class="button button-secondary button-small select-source-button" type="button">Selecionar</button>
    <button class="icon-button remove-source-button" type="button" title="Remover">×</button>`;
  const input = row.querySelector('.source-path-input');
  row.querySelector('.select-source-button').addEventListener('click', () => openPathPicker('source', input));
  row.querySelector('.remove-source-button').addEventListener('click', () => { row.remove(); updateSourceRows(); });
  sourceRows.appendChild(row);
  updateSourceRows();
  if (focus) input.focus();
}

function setSourceRows(values = []) {
  sourceRows.innerHTML = '';
  (values.length ? values : ['']).forEach((value) => addSourceRow(value));
}

$('#addSourceButton').addEventListener('click', () => addSourceRow('', true));

function resetBackupForm() {
  editingPresetId = null;
  $('#backupForm').reset();
  $('#copyMode').value = 'update';
  $('#backupProfile').value = activeProfileId;
  setSourceRows();
  setMessage($('#formError'), '');
}

function openBackupSetup(preset = null) {
  if (!profilesCache.length) { openProfileSetup(); return; }
  Object.values(panels).forEach((panel) => { panel.hidden = true; });
  profileSetupPanel.hidden = true;
  backupSetupPanel.hidden = false;
  setMessage($('#formError'), '');
  editingPresetId = preset?.id || null;
  $('#backupSetupTitle').textContent = preset ? 'Editar backup' : 'Novo backup';
  $('#headerContext').textContent = preset ? 'Editar backup' : 'Novo backup';
  $('#backupName').value = preset?.name || '';
  $('#backupProfile').value = preset?.profile_id || activeProfileId;
  $('#destinationSubdirectory').value = preset?.destination_subdirectory || '';
  $('#copyMode').value = preset?.mode || 'update';
  setSourceRows(preset?.sources || []);
  window.scrollTo({ top: 0, behavior: 'smooth' });
}

$('#openNewBackupButton').addEventListener('click', () => openBackupSetup());
$('#emptyNewBackupButton').addEventListener('click', () => openBackupSetup());
$('#cancelBackupSetupButton').addEventListener('click', () => { resetBackupForm(); showView('backups'); });

$('#backupForm').addEventListener('submit', async (event) => {
  event.preventDefault();
  setMessage($('#formError'), '');
  const payload = {
    name: $('#backupName').value.trim(),
    profile_id: $('#backupProfile').value,
    sources: sourceValues(),
    destination_subdirectory: $('#destinationSubdirectory').value.trim(),
    mode: $('#copyMode').value
  };
  if (!payload.name || !payload.profile_id || !payload.sources.length) {
    setMessage($('#formError'), 'Informe o nome, o perfil e ao menos uma origem.', 'error');
    return;
  }
  const button = $('#saveBackupButton');
  button.disabled = true;
  button.textContent = 'Salvando...';
  try {
    const wasEditing = Boolean(editingPresetId);
    const url = editingPresetId ? `/api/presets/${editingPresetId}` : '/api/presets';
    const method = editingPresetId ? 'PUT' : 'POST';
    await requestJson(url, {
      method,
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(payload)
    });
    activeProfileId = payload.profile_id;
    localStorage.setItem('backup-active-profile', activeProfileId);
    profileSelect.value = activeProfileId;
    await loadProfiles();
    await loadPresets();
    resetBackupForm();
    showView('backups');
    showGlobalMessage(wasEditing ? 'Backup atualizado.' : 'Backup criado.', 'success');
  } catch (error) {
    setMessage($('#formError'), error.message, 'error');
  } finally {
    button.disabled = false;
    button.textContent = 'Salvar';
  }
});

function updateSelectionUi() {
  const existing = new Set(presetsCache.map((preset) => preset.id));
  selectedPresetIds = new Set([...selectedPresetIds].filter((id) => existing.has(id)));
  const count = selectedPresetIds.size;
  $('#selectionToolbar').hidden = presetsCache.length === 0 || !activeProfileId;
  $('#selectionCount').textContent = `${count} selecionado${count === 1 ? '' : 's'}`;
  $('#executeSelectedButton').disabled = batchActive || count === 0;
  $('#selectAllCheckbox').disabled = batchActive || presetsCache.length === 0;
  $('#selectAllCheckbox').checked = count > 0 && count === presetsCache.length;
  $('#selectAllCheckbox').indeterminate = count > 0 && count < presetsCache.length;
  $$('.preset-card').forEach((card) => {
    const selected = selectedPresetIds.has(card.dataset.presetId);
    card.classList.toggle('selected', selected);
    card.querySelector('.preset-checkbox').checked = selected;
  });
  renderActiveProfile();
}

async function loadPresets() {
  presetList.innerHTML = '';
  if (!activeProfileId) {
    presetsCache = [];
    $('#emptyPresets').hidden = true;
    updateSelectionUi();
    return [];
  }
  try {
    const data = await requestJson(`/api/presets?profile_id=${encodeURIComponent(activeProfileId)}`);
    presetsCache = data.presets || [];
    $('#emptyPresets').hidden = presetsCache.length > 0;
    presetsCache.forEach((preset) => presetList.appendChild(createPresetCard(preset)));
    updateSelectionUi();
    return presetsCache;
  } catch (error) {
    showGlobalMessage(error.message);
    return [];
  }
}

function createPresetCard(preset) {
  const sources = preset.sources || [];
  const ready = preset.source_available && preset.profile_available && preset.destination_writable;
  const [runText, runClass] = statusLabel(preset.last_status);
  const sourceSummary = sources.length === 1
    ? sources[0]
    : `${sources.length} origens · ${sources.slice(0, 3).map(pathBaseName).join(', ')}${sources.length > 3 ? '…' : ''}`;
  const destination = preset.destination_subdirectory || 'Raiz do perfil';
  let availability = 'Pronto';
  if (!preset.profile_available) availability = 'Destino desconectado';
  else if (!preset.source_available) availability = 'Origem indisponível';
  else if (!preset.destination_writable) availability = 'Destino sem gravação';

  const card = document.createElement('article');
  card.className = 'preset-card';
  card.dataset.presetId = preset.id;
  card.innerHTML = `
    <input class="preset-checkbox" type="checkbox" aria-label="Selecionar ${escapeHtml(preset.name)}">
    <div class="preset-main">
      <div class="preset-title-row"><span class="availability-dot ${ready ? '' : 'unavailable'}" title="${escapeHtml(availability)}"></span><h3>${escapeHtml(preset.name)}</h3></div>
      <div class="preset-route" title="${escapeHtml(sources.join('\n'))}"><code>${escapeHtml(sourceSummary)}</code><span>→</span><code>${escapeHtml(destination)}</code></div>
      <div class="preset-meta"><span>${escapeHtml(modeLabel(preset.mode))}</span><span>${escapeHtml(formatDate(preset.last_run_at))}</span><span class="run-state ${runClass}">${escapeHtml(runText)}</span>${ready ? '' : `<span class="run-state error">${escapeHtml(availability)}</span>`}</div>
    </div>
    <div class="preset-actions">
      <button class="button button-primary button-small run-action" type="button" ${ready ? '' : 'disabled'}>Executar</button>
      <details class="action-menu"><summary>⋯</summary><div class="action-menu-popover"><button class="edit-action" type="button">Editar</button><button class="duplicate-action" type="button">Duplicar</button><button class="delete-action" type="button">Excluir</button></div></details>
    </div>`;

  card.querySelector('.preset-checkbox').addEventListener('change', (event) => {
    if (event.target.checked) selectedPresetIds.add(preset.id); else selectedPresetIds.delete(preset.id);
    updateSelectionUi();
  });
  card.querySelector('.run-action').addEventListener('click', () => startBatch([preset.id]));
  card.querySelector('.edit-action').addEventListener('click', () => !batchActive && openBackupSetup(preset));
  card.querySelector('.duplicate-action').addEventListener('click', async () => {
    if (batchActive) return;
    try {
      await requestJson(`/api/presets/${preset.id}/duplicate`, { method: 'POST' });
      await loadPresets();
      showGlobalMessage('Backup duplicado.', 'success');
    } catch (error) { showGlobalMessage(error.message); }
  });
  card.querySelector('.delete-action').addEventListener('click', async () => {
    if (batchActive || !window.confirm(`Excluir “${preset.name}”?`)) return;
    try {
      await requestJson(`/api/presets/${preset.id}`, { method: 'DELETE' });
      selectedPresetIds.delete(preset.id);
      await loadProfiles();
      await loadPresets();
      showGlobalMessage('Backup excluído.', 'success');
    } catch (error) { showGlobalMessage(error.message); }
  });
  card.querySelectorAll('.action-menu-popover button').forEach((button) => button.addEventListener('click', () => card.querySelector('.action-menu').removeAttribute('open')));
  return card;
}

$('#selectAllCheckbox').addEventListener('change', (event) => {
  selectedPresetIds = event.target.checked ? new Set(presetsCache.map((preset) => preset.id)) : new Set();
  updateSelectionUi();
});
$('#executeSelectedButton').addEventListener('click', () => startBatch([...selectedPresetIds]));
$('#executeAllButton').addEventListener('click', () => startBatch(presetsCache.map((preset) => preset.id)));

document.addEventListener('click', (event) => {
  $$('.action-menu[open]').forEach((menu) => { if (!menu.contains(event.target)) menu.removeAttribute('open'); });
});

async function loadHistory() {
  historyList.innerHTML = '';
  if (!activeProfileId) {
    $('#emptyHistory').hidden = false;
    return;
  }
  try {
    const data = await requestJson(`/api/history?profile_id=${encodeURIComponent(activeProfileId)}&limit=50`);
    const runs = data.runs || [];
    $('#emptyHistory').hidden = runs.length > 0;
    runs.forEach((run) => {
      const [label, kind] = statusLabel(run.status);
      const item = document.createElement('article');
      item.className = 'history-item';
      item.innerHTML = `<div class="history-main"><strong>${escapeHtml(run.preset_name)}</strong><small>${escapeHtml(formatDate(run.finished_at))}${run.error ? ` · ${escapeHtml(run.error)}` : ''}</small></div><span class="history-status run-state ${kind}">${escapeHtml(label)}</span>`;
      historyList.appendChild(item);
    });
  } catch (error) { showGlobalMessage(error.message); }
}

$('#refreshHistoryButton').addEventListener('click', loadHistory);

function setExecutionControls(active) {
  batchActive = active;
  $$('.run-action, .edit-action, .duplicate-action, .delete-action, .edit-profile, .delete-profile').forEach((button) => { button.disabled = active; });
  updateSelectionUi();
}

async function startBatch(ids) {
  if (batchActive || !ids.length) return;
  try {
    const data = await requestJson('/api/batches', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ preset_ids: ids })
    });
    currentBatchId = data.batch_id;
    selectedPresetIds.clear();
    showProgress();
    pollBatch();
  } catch (error) { showGlobalMessage(error.message); }
}

function showProgress(batch = null) {
  clearTimeout(pollTimer);
  showView('backups');
  $('#progressPanel').hidden = false;
  $('#cancelBatchButton').hidden = false;
  $('#cancelBatchButton').disabled = false;
  $('#cancelBatchButton').textContent = 'Cancelar';
  $('#closeProgressButton').hidden = true;
  $('#resultNotice').hidden = true;
  $('#progressTrack').classList.add('indeterminate');
  setExecutionControls(true);
  if (batch) renderBatch(batch);
}

async function pollBatch() {
  if (!currentBatchId) return;
  try {
    const batch = await requestJson(`/api/batches/${currentBatchId}`);
    renderBatch(batch);
    if (!['completed', 'completed_with_errors', 'failed', 'cancelled'].includes(batch.status)) {
      pollTimer = window.setTimeout(pollBatch, 650);
    } else {
      await loadProfiles();
      await loadPresets();
      setExecutionControls(false);
    }
  } catch (error) {
    setMessage($('#resultNotice'), error.message, 'error');
    $('#cancelBatchButton').hidden = true;
    $('#closeProgressButton').hidden = false;
    setExecutionControls(false);
  }
}

function renderBatch(batch) {
  const terminal = ['completed', 'completed_with_errors', 'failed', 'cancelled'].includes(batch.status);
  const map = {
    queued: ['Preparando', 'Preparando', 'running'],
    running: ['Backup em andamento', 'Executando', 'running'],
    completed: ['Execução concluída', 'Concluído', 'success'],
    completed_with_errors: ['Concluído com alertas', 'Atenção', 'warning'],
    cancelled: ['Execução cancelada', 'Cancelado', 'warning'],
    failed: ['Execução falhou', 'Erro', 'error']
  };
  const [title, badge, kind] = map[batch.status] || ['Execução', batch.status, 'running'];
  const job = batch.current_job;
  $('#progressTitle').textContent = title;
  $('#statusBadge').textContent = badge;
  $('#statusBadge').className = `status-badge status-${kind}`;
  $('#progressRoute').textContent = batch.current_preset_name
    ? `${batch.current_index}/${batch.total_backups} · ${batch.current_preset_name}`
    : `${batch.processed_backups}/${batch.total_backups} processados`;
  const percent = Number(batch.percent) || 0;
  $('#progressBar').style.width = `${percent}%`;
  $('#progressTrack').setAttribute('aria-valuenow', Math.round(percent));
  $('#percentText').textContent = `${percent.toFixed(0)}%`;
  $('#progressTrack').classList.toggle('indeterminate', batch.status === 'queued' || Boolean(job && ['preparing', 'scanning'].includes(job.phase || job.status)));
  $('#currentLabel').textContent = batch.error || job?.error || job?.current_file || (terminal ? 'Finalizado' : 'Validando...');
  $('#transferText').textContent = job?.transfer_total_bytes > 0
    ? `${formatBytes(job.transferred_bytes)} / ${formatBytes(job.transfer_total_bytes)}`
    : terminal ? `${batch.successful_backups} concluído(s)` : 'Preparando';
  $('#backupsStat').textContent = `${batch.processed_backups} / ${batch.total_backups}`;
  $('#processedStat').textContent = `${batch.processed_files} / ${batch.total_files}`;
  $('#copiedStat').textContent = batch.copied_files;
  $('#failedStat').textContent = batch.failed_files || batch.attention_backups;
  $('#elapsedStat').textContent = formatDuration(batch.elapsed_seconds);
  $('#logContent').textContent = (batch.logs || []).join('\n');
  $$('.preset-card').forEach((card) => card.classList.toggle('running', card.dataset.presetId === batch.current_preset_id && !terminal));

  if (!terminal) return;
  $('#cancelBatchButton').hidden = true;
  $('#closeProgressButton').hidden = false;
  if (batch.status === 'completed') setMessage($('#resultNotice'), 'Backup concluído.', 'success');
  else if (batch.status === 'completed_with_errors') setMessage($('#resultNotice'), 'Concluído com itens que exigem atenção.', 'warning');
  else if (batch.status === 'cancelled') setMessage($('#resultNotice'), 'Execução cancelada com segurança.', 'warning');
  else setMessage($('#resultNotice'), batch.error || 'Não foi possível concluir.', 'error');
}

$('#cancelBatchButton').addEventListener('click', async () => {
  if (!currentBatchId) return;
  const button = $('#cancelBatchButton');
  button.disabled = true;
  button.textContent = 'Cancelando...';
  try { await requestJson(`/api/batches/${currentBatchId}/cancel`, { method: 'POST' }); }
  catch (error) { showGlobalMessage(error.message); button.disabled = false; button.textContent = 'Cancelar'; }
});

$('#closeProgressButton').addEventListener('click', () => {
  clearTimeout(pollTimer);
  currentBatchId = null;
  $('#progressPanel').hidden = true;
  setExecutionControls(false);
});

// Explorador ---------------------------------------------------------------
function storageIcon(type) {
  return { home: '⌂', filesystem: '▣', usb: '▱', network: '⇄', drive: '▰' }[type] || '▰';
}

function rootMetadata(root) {
  const parts = [];
  if (root.filesystem) parts.push(root.filesystem);
  if (root.free_bytes) parts.push(`${formatBytes(root.free_bytes)} livres`);
  return parts.join(' · ');
}

function createStorageLocation(root) {
  const button = document.createElement('button');
  button.type = 'button';
  button.className = `storage-location${root.mounted === false ? ' unmounted' : ''}`;
  const state = root.mounted === false ? ['Não montado', 'state-unmounted'] : root.writable === false ? ['Somente leitura', 'state-read-only'] : ['Disponível', 'state-ready'];
  button.innerHTML = `
    <span class="storage-location-icon">${storageIcon(root.icon)}</span>
    <span class="storage-location-copy"><strong>${escapeHtml(root.name)}</strong><code>${escapeHtml(root.path || root.device || '')}</code><small>${escapeHtml(rootMetadata(root))}</small></span>
    <span class="storage-location-state ${state[1]}">${state[0]}</span>`;
  button.disabled = root.mounted === false || !root.path;
  button.addEventListener('click', () => browseTo(root.path));
  return button;
}

function appendStorageGroup(title, items, subtitle = '') {
  if (!items.length) return;
  const section = document.createElement('section');
  section.className = 'storage-group';
  section.innerHTML = `<div class="storage-group-heading"><strong>${escapeHtml(title)}</strong>${subtitle ? `<small>${escapeHtml(subtitle)}</small>` : ''}</div><div class="storage-location-list"></div>`;
  const list = section.querySelector('.storage-location-list');
  items.forEach((item) => list.appendChild(createStorageLocation(item)));
  browserEntries.appendChild(section);
}

function renderBrowserStorageStatus(storage) {
  if (!storage) { browserStatus.hidden = true; return; }
  browserStatus.hidden = false;
  browserStatus.className = `browser-status ${storage.writable ? 'writable' : 'read-only'}`;
  browserStatus.textContent = `${storage.writable ? 'Gravação disponível' : 'Sem permissão de gravação'}${storage.free_bytes ? ` · ${formatBytes(storage.free_bytes)} livres` : ''}`;
}

function updateHiddenInfo(count = 0) {
  hiddenItemsInfo.textContent = showHiddenItems ? 'Itens ocultos visíveis' : count ? `${count} oculto(s)` : '';
}

function closeNewFolderForm() {
  newFolderForm.hidden = true;
  newFolderName.value = '';
}

function updateChooseButton() {
  const destinationMode = pickerTarget?.type === 'profileDestination';
  let enabled = Boolean(currentBrowserPath);
  if (selectedEntry) enabled = selectedEntry.type === 'directory' || !destinationMode;
  if (destinationMode) enabled = enabled && (selectedEntry ? selectedEntry.writable !== false : currentBrowserWritable);
  $('#chooseCurrentButton').disabled = !enabled;
}

function selectBrowserEntry(entry, button) {
  selectedEntry = entry;
  $$('.browser-entry').forEach((item) => item.classList.remove('selected'));
  button.classList.add('selected');
  updateChooseButton();
}

function createBrowserEntry(entry) {
  const button = document.createElement('button');
  button.type = 'button';
  button.className = `browser-entry${entry.writable === false ? ' read-only' : ''}`;
  button.dataset.path = entry.path;
  button.innerHTML = `<span class="browser-entry-icon">${entry.type === 'directory' ? '▸' : '•'}</span><span class="browser-entry-name">${escapeHtml(entry.name)}</span><small>${entry.type === 'file' ? formatBytes(entry.size) : ''}</small>`;
  button.addEventListener('click', () => selectBrowserEntry(entry, button));
  button.addEventListener('dblclick', () => {
    if (entry.type === 'directory') browseTo(entry.path);
    else if (pickerTarget?.type === 'source') choosePath(entry.path);
  });
  return button;
}

async function showRoots() {
  try {
    setMessage(browserMessage, '');
    closeNewFolderForm();
    currentBrowserPath = '';
    currentBrowserWritable = false;
    selectedEntry = null;
    browserPath.value = '';
    browserPath.dataset.parent = '';
    newFolderButton.disabled = true;
    browserStatus.hidden = true;
    updateChooseButton();
    const data = await requestJson('/api/roots');
    browserEntries.innerHTML = '';
    browserEntries.classList.add('roots-view');
    const intro = document.createElement('div');
    intro.className = 'storage-intro';
    intro.innerHTML = '<div><strong>Locais disponíveis</strong><small>Selecione um disco ou pasta.</small></div><button class="button button-secondary button-small" type="button">↻ Atualizar</button>';
    intro.querySelector('button').addEventListener('click', showRoots);
    browserEntries.appendChild(intro);
    const main = data.roots.filter((root) => root.group === 'main' && root.mounted !== false);
    const storage = data.roots.filter((root) => root.group === 'storage' && root.mounted !== false);
    const unmounted = data.roots.filter((root) => root.mounted === false || root.group === 'unmounted');
    appendStorageGroup('Locais principais', main);
    appendStorageGroup('Discos e unidades', storage);
    appendStorageGroup('Não montados', unmounted);
    if (data.platform === 'Linux') {
      const help = document.createElement('div');
      help.className = 'linux-mount-help';
      help.textContent = 'Disco ausente? Monte-o no gerenciador de arquivos e clique em Atualizar.';
      browserEntries.appendChild(help);
    }
  } catch (error) { setMessage(browserMessage, error.message, 'error'); }
}

async function browseTo(path, selectPath = null) {
  try {
    setMessage(browserMessage, '');
    closeNewFolderForm();
    const query = new URLSearchParams({ path, show_hidden: showHiddenItems ? '1' : '0' });
    const data = await requestJson(`/api/browse?${query}`);
    currentBrowserPath = data.current;
    currentBrowserWritable = Boolean(data.writable);
    selectedEntry = null;
    browserPath.value = data.current;
    browserPath.dataset.parent = data.parent || '';
    newFolderButton.disabled = !currentBrowserWritable;
    browserEntries.innerHTML = '';
    browserEntries.classList.remove('roots-view');
    renderBrowserStorageStatus(data.storage);
    updateHiddenInfo(data.hidden_count);
    if (!data.entries.length) {
      const empty = document.createElement('div');
      empty.className = 'browser-empty';
      empty.textContent = 'Pasta vazia';
      browserEntries.appendChild(empty);
    } else data.entries.forEach((entry) => browserEntries.appendChild(createBrowserEntry(entry)));
    const desired = selectPath || data.selected_path;
    if (desired) {
      const entry = data.entries.find((item) => item.path === desired);
      const button = $$('.browser-entry').find((item) => item.dataset.path === desired);
      if (entry && button) selectBrowserEntry(entry, button);
    }
    updateChooseButton();
  } catch (error) { setMessage(browserMessage, error.message, 'error'); }
}

function choosePath(path) {
  if (pickerTarget?.type === 'source' && pickerTarget.input) pickerTarget.input.value = path;
  if (pickerTarget?.type === 'profileDestination') $('#profileDestination').value = path;
  dialog.close();
}

async function openPathPicker(type, input = null) {
  pickerTarget = { type, input };
  selectedEntry = null;
  currentBrowserWritable = false;
  $('#dialogTitle').textContent = type === 'source' ? 'Selecionar origem' : 'Selecionar destino do perfil';
  $('#selectionHint').textContent = type === 'source' ? 'Escolha um arquivo ou pasta.' : 'Escolha uma pasta gravável.';
  dialog.showModal();
  const initial = type === 'source' ? input?.value.trim() : $('#profileDestination').value.trim();
  if (initial) await browseTo(initial); else await showRoots();
}

async function createFolderCurrent() {
  const name = newFolderName.value.trim();
  if (!currentBrowserPath || !currentBrowserWritable || !name) {
    setMessage(browserMessage, 'Informe um nome em uma pasta gravável.', 'error');
    return;
  }
  try {
    const data = await requestJson('/api/folders', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ parent: currentBrowserPath, name })
    });
    await browseTo(currentBrowserPath, data.path);
  } catch (error) { setMessage(browserMessage, error.message, 'error'); }
}

$('#rootButton').addEventListener('click', showRoots);
$('#parentButton').addEventListener('click', () => browserPath.dataset.parent ? browseTo(browserPath.dataset.parent) : showRoots());
$('#goButton').addEventListener('click', () => browseTo(browserPath.value.trim()));
browserPath.addEventListener('keydown', (event) => { if (event.key === 'Enter') { event.preventDefault(); browseTo(browserPath.value.trim()); } });
newFolderButton.addEventListener('click', () => { newFolderForm.hidden = false; newFolderName.focus(); });
$('#createFolderButton').addEventListener('click', createFolderCurrent);
$('#cancelFolderButton').addEventListener('click', closeNewFolderForm);
newFolderName.addEventListener('keydown', (event) => { if (event.key === 'Enter') { event.preventDefault(); createFolderCurrent(); } });
showHiddenCheckbox.addEventListener('change', () => {
  showHiddenItems = showHiddenCheckbox.checked;
  localStorage.setItem('backup-show-hidden', String(showHiddenItems));
  if (currentBrowserPath) browseTo(currentBrowserPath); else updateHiddenInfo();
});
$('#chooseCurrentButton').addEventListener('click', () => {
  if ($('#chooseCurrentButton').disabled) return;
  if (selectedEntry) choosePath(selectedEntry.path); else choosePath(currentBrowserPath);
});
$('#closeDialogButton').addEventListener('click', () => dialog.close());
$('#cancelDialogButton').addEventListener('click', () => dialog.close());
dialog.addEventListener('close', closeNewFolderForm);

async function initialize() {
  setSourceRows();
  await loadProfiles();
  await loadPresets();
  showView('backups');
  try {
    const data = await requestJson('/api/batches/active');
    if (data.batch) {
      currentBatchId = data.batch.batch_id;
      showProgress(data.batch);
      pollBatch();
    }
  } catch (error) { showGlobalMessage(error.message); }
}

initialize();
