(() => {
  const el = id => document.getElementById(id);
  const dlg = el('directory-dialog'), input = el('media-path');
  let current = '/storage', parent = null, sequence = 0, ready = false;
  const bytes = n => (n / 1073741824).toFixed(2) + ' GB';
  async function browse(path) {
    const seq = ++sequence;
    ready = false; el('browse-select').disabled = true; el('browse-up').disabled = true;
    el('directory-error').textContent = ''; el('directory-list').replaceChildren();
    try {
      const r = await fetch('/api/storage/directories?path=' + encodeURIComponent(path), {credentials:'same-origin'});
      if (!r.ok) throw new Error('无法读取此目录，请尝试媒体根目录或检查权限。');
      const d = await r.json(); if (seq !== sequence) return;
      current = d.path; parent = d.parent;
      el('directory-host').textContent = 'VPS 路径：' + d.host_path + '（容器：' + d.path + '）';
      el('directory-space').textContent = d.virtual ? '请选择磁盘' : '剩余 ' + bytes(d.free_bytes) + ' / ' + bytes(d.total_bytes);
      el('browse-up').disabled = !parent;
      for (const folder of d.directories) {
        const b = document.createElement('button'); b.type = 'button'; b.className = 'secondary folder';
        b.textContent = '▸  ' + folder.name + (folder.total_bytes ? '　剩余 ' + bytes(folder.free_bytes) + ' / ' + bytes(folder.total_bytes) : ''); b.addEventListener('click', () => browse(folder.path)); el('directory-list').append(b);
      }
      if (!d.directories.length) el('directory-list').textContent = '暂无子目录';
      if (d.truncated) el('directory-error').textContent = '仅显示前 1000 个子目录；可手动输入完整路径。';
      ready = !d.virtual; el('browse-select').disabled = !ready;
    } catch (e) {
      if (seq !== sequence) return;
      el('directory-error').textContent = e.message;
      const b = document.createElement('button'); b.type = 'button'; b.className = 'secondary'; b.textContent = '返回磁盘列表'; b.onclick = () => browse('/storage'); el('directory-list').append(b);
    }
  }
  el('browse-open').onclick = () => { el('new-folder').value = ''; dlg.showModal(); browse('/storage'); };
  el('browse-close').onclick = () => dlg.close();
  el('browse-up').onclick = () => { if (parent) browse(parent); };
  el('browse-select').onclick = () => {
    if (!ready) return;
    const name = el('new-folder').value.trim();
    if (name && (name === '.' || name === '..' || /[\/\\\x00-\x1f]/.test(name))) { el('directory-error').textContent = '请输入单个有效的目录名称'; return; }
    input.value = current + (name ? '/' + name : ''); dlg.close();
  };
})();
