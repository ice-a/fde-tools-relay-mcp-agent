'use strict';

// Build a bounded Markdown subset with DOM nodes. Raw HTML always remains text.
function renderMarkdown(markdown) {
  const root = document.createDocumentFragment();
  const lines = String(markdown).replace(/\r\n?/g, '\n').split('\n');
  function inline(parent, value) {
    const tokens = /\\([\\`*_[\]{}()#+.!>~-])|`([^`\n]+)`|\[([^\]\n]+)\]\(([^\s)]+)\)|\*\*([^*\n]+)\*\*|\*([^*\n]+)\*/g;
    let last = 0;
    for (const match of value.matchAll(tokens)) {
      parent.append(document.createTextNode(value.slice(last, match.index)));
      if (match[1]) parent.append(document.createTextNode(match[1]));
      else if (match[2]) {
        const code = document.createElement('code');
        code.textContent = match[2];
        parent.append(code);
      } else if (match[3]) {
        let target;
        try {
          const url = new URL(match[4], location.href);
          if (!['http:', 'https:'].includes(url.protocol)) throw new Error();
          target = document.createElement('a');
          target.href = url.href;
          target.rel = 'noreferrer noopener';
          target.target = '_blank';
        } catch { target = document.createElement('span'); }
        target.textContent = match[3];
        parent.append(target);
      } else {
        const emphasis = document.createElement(match[5] ? 'strong' : 'em');
        emphasis.textContent = match[5] || match[6];
        parent.append(emphasis);
      }
      last = match.index + match[0].length;
    }
    parent.append(document.createTextNode(value.slice(last)));
  }
  let index = 0;
  while (index < lines.length) {
    const line = lines[index++];
    if (!line.trim()) continue;
    const fence = line.match(/^ {0,3}(`{3,}|~{3,})(.*)$/);
    if (fence) {
      const content = [];
      const close = new RegExp('^ {0,3}' + fence[1][0] + '{' + fence[1].length + ',}\\s*$');
      while (index < lines.length && !close.test(lines[index])) content.push(lines[index++]);
      if (index < lines.length) index++;
      const pre = document.createElement('pre');
      const code = document.createElement('code');
      code.textContent = content.join('\n');
      pre.append(code);
      root.append(pre);
      continue;
    }
    const heading = line.match(/^ {0,3}(#{1,6})\s+(.+?)\s*#*$/);
    if (heading) {
      const node = document.createElement('h' + heading[1].length);
      inline(node, heading[2]);
      root.append(node);
      continue;
    }
    if (/^ {0,3}(?:-{3,}|\*{3,}|_{3,})\s*$/.test(line)) {
      root.append(document.createElement('hr'));
      continue;
    }
    const list = line.match(/^\s*(?:([-+*])|([0-9]+)[.)])\s+(.*)$/);
    if (list) {
      const node = document.createElement(list[2] ? 'ol' : 'ul');
      if (list[2]) node.start = Number(list[2]);
      let current = list;
      while (current) {
        const row = document.createElement('li');
        inline(row, current[3]);
        node.append(row);
        current = (lines[index] || '').match(list[2] ? /^\s*()([0-9]+)[.)]\s+(.*)$/ : /^\s*([-+*])()\s+(.*)$/);
        if (current) index++;
      }
      root.append(node);
      continue;
    }
    if (/^\s*>/.test(line)) {
      const quote = document.createElement('blockquote');
      const content = [line.replace(/^\s*>\s?/, '')];
      while (/^\s*>/.test(lines[index] || '')) content.push(lines[index++].replace(/^\s*>\s?/, ''));
      inline(quote, content.join('\n'));
      root.append(quote);
      continue;
    }
    if (line.includes('|') && /^\s*\|?\s*:?-+:?\s*\|/.test(lines[index] || '')) {
      index++;
      const table = document.createElement('table');
      const addRow = (value, tag) => {
        const row = document.createElement('tr');
        for (const cell of value.trim().replace(/^\||\|$/g, '').split('|')) {
          const node = document.createElement(tag);
          inline(node, cell.trim());
          row.append(node);
        }
        table.append(row);
      };
      addRow(line, 'th');
      while ((lines[index] || '').includes('|')) addRow(lines[index++], 'td');
      root.append(table);
      continue;
    }
    const paragraph = document.createElement('p');
    const content = [line];
    while (index < lines.length && lines[index].trim() && !/^ {0,3}(?:#{1,6}\s|`{3}|~{3}|>|[-+*]\s|[0-9]+[.)]\s)/.test(lines[index])) {
      content.push(lines[index++]);
    }
    inline(paragraph, content.join('\n'));
    root.append(paragraph);
  }
  return root;
}
