'use strict';
const elementById = id => document.getElementById(id);
const evidenceParams = new URLSearchParams(location.search);
const artifact = evidenceParams.get('artifact') || '';
let evidence, fileRequest = 0, downloadFile;
async function readEvidence(file) {
  const params = new URLSearchParams({artifact});
  if (file) params.set('file', file);
  const response = await fetch('/api/evidence?' + params, {cache:'no-store'});
  const result = await response.json();
  if (!response.ok) throw new Error(result.error || '证据读取失败');
  return result;
}
function showEvidenceError(error) {
  elementById('evidence-error').hidden = false;
  elementById('evidence-error').textContent = error.message;
}
async function loadEvidenceFile(file) {
  const request = ++fileRequest;
  elementById('evidence-error').hidden = true;
  elementById('evidence-content').hidden = true;
  elementById('evidence-binary').hidden = true;
  elementById('evidence-download').hidden = true;
  downloadFile = null;
  if (!file) { elementById('evidence-hash').textContent = ''; return; }
  const manifest = evidence.files.find(row => row.name === file);
  elementById('evidence-hash').textContent = '正在校验并读取…';
  const result = await readEvidence(file);
  if (request !== fileRequest) return;
  elementById('evidence-hash').textContent = manifest.size + ' 字节 · SHA-256 ' + manifest.sha256;
  const binary = result.content_encoding === 'base64';
  downloadFile = {name:file, content:result.content, binary};
  elementById('evidence-download').hidden = false;
  elementById('evidence-content').hidden = binary;
  elementById('evidence-binary').hidden = !binary;
  if (binary) {
    elementById('evidence-binary').textContent = file + ' 为二进制文件，可以下载后查看。';
    elementById('evidence-content').textContent = '';
  } else elementById('evidence-content').textContent = result.content;
}
async function initializeEvidence() {
  evidence = await readEvidence();
  elementById('evidence-title').textContent = evidence.title;
  document.title = evidence.title + ' / Relay';
  elementById('evidence-meta').textContent = evidence.kind + ' · ' + evidence.created_at;
  elementById('evidence-result').textContent = JSON.stringify(evidence.result, null, 2);
  const files = elementById('evidence-files');
  for (const file of evidence.files) files.add(new Option(file.name, file.name));
  if (evidence.session_id && evidence.step_id) {
    const target = elementById('evidence-task');
    target.href = '/?' + new URLSearchParams({session:evidence.session_id, step:evidence.step_id});
    target.hidden = false;
  }
  const selected = evidenceParams.get('file');
  if (selected && evidence.files.some(file => file.name === selected)) {
    files.value = selected;
    await loadEvidenceFile(selected);
  }
}
elementById('evidence-files').addEventListener('change', event => loadEvidenceFile(event.target.value).catch(showEvidenceError));
elementById('evidence-download').addEventListener('click', () => {
  if (!downloadFile) return;
  const data = downloadFile.binary
    ? Uint8Array.from(atob(downloadFile.content), character => character.charCodeAt(0))
    : downloadFile.content;
  const url = URL.createObjectURL(new Blob([data], {type:'application/octet-stream'}));
  const anchor = document.createElement('a');
  anchor.href = url;
  anchor.download = downloadFile.name;
  anchor.click();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
});
initializeEvidence().catch(showEvidenceError);
