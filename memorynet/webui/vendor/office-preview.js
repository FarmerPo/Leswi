// Presentation only. The server turns the package into bounded text data.
function node(tag, text = '') {
  const el = document.createElement(tag);
  el.textContent = text;
  return el;
}

function table(rows, spreadsheet = false) {
  const result = node('table'), body = result.createTBody();
  for (const row of rows) {
    const entry = body.insertRow();
    if (spreadsheet) {
      const number = node('th', row[0]); number.scope = 'row'; entry.append(number);
    }
    for (const cell of spreadsheet ? row[1] : row) entry.insertCell().textContent = cell;
  }
  return result;
}

export function renderOffice(data) {
  const root = node('article'); root.className = 'file-office';
  const limited = () => node('small', '文件较大，预览只显示部分内容。');
  if (data.kind === 'docx') {
    for (const [kind, value] of data.blocks) root.append(kind === 'table' ? table(value) : node(/^h[1-6]$/.test(kind) ? kind : 'p', value));
  } else if (data.kind === 'xlsx' && data.sheets.length) {
    const select = node('select'), view = node('div');
    select.setAttribute('aria-label', '工作表');
    for (const sheet of data.sheets) {
      const option = node('option', sheet.name); option.dataset.i18nSkip = ''; select.append(option);
    }
    const showSheet = () => {
      const sheet = data.sheets[select.selectedIndex];
      const grid = table(sheet.rows, true); grid.dataset.i18nSkip = '';
      view.replaceChildren(sheet.rows.length ? grid : node('p', '工作表没有可预览的数据。'));
      if (sheet.clipped) view.append(limited());
    };
    select.onchange = showSheet; root.append(select, view); showSheet();
  } else if (data.kind === 'pptx') {
    for (const [index, lines] of data.slides.entries()) {
      const page = node('section'); page.className = 'file-slide';
      page.append(node('h3', `第 ${index + 1} 页`));
      if (lines.length) for (const line of lines) { const p = node('p', line); p.dataset.i18nSkip = ''; page.append(p); }
      else page.append(node('small', '这一页没有文本。'));
      root.append(page);
    }
  }
  if (data.kind === 'docx') root.dataset.i18nSkip = '';
  if (!root.childNodes.length) root.append(node('p', '文件没有可预览的内容。'));
  if (data.clipped) root.append(limited());
  return root;
}
