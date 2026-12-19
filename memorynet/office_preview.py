"""Read display text from OOXML packages without executing document content."""
import io
import posixpath
import re
import zipfile
from xml.etree import ElementTree as XML

from .attachments import zip_entries

W = '{http://schemas.openxmlformats.org/wordprocessingml/2006/main}'
S = '{http://schemas.openxmlformats.org/spreadsheetml/2006/main}'
P = '{http://schemas.openxmlformats.org/presentationml/2006/main}'
A = '{http://schemas.openxmlformats.org/drawingml/2006/main}'
R = '{http://schemas.openxmlformats.org/officeDocument/2006/relationships}'
MAX_ROWS, MAX_COLUMNS, MAX_SHEETS = 500, 80, 40
MAX_CHARACTERS = 500_000


def _xml(archive, path):
    raw = archive.read(path)
    if re.search(br'<!\s*(?:DOCTYPE|ENTITY)', raw.replace(b'\x00', b''), re.I):
        raise ValueError('文档包含无法安全预览的 XML。')
    return XML.fromstring(raw)


def _parts(archive, path):
    folder, name = posixpath.split(path)
    rels = _xml(archive, posixpath.join(folder, '_rels', name + '.rels'))
    return {node.get('Id'): posixpath.normpath(target.lstrip('/') if target.startswith('/') else posixpath.join(folder, target))
            for node in rels if node.get('TargetMode') != 'External' and (target := node.get('Target'))}


def _word_text(node):
    return ''.join(item.text or '' if item.tag == W + 't' else '\t' if item.tag == W + 'tab' else '\n'
                   for item in node.iter() if item.tag in (W + 't', W + 'tab', W + 'br', W + 'cr'))


def _word(archive):
    body = _xml(archive, 'word/document.xml').find(W + 'body')
    if body is None:
        raise ValueError('Word 文件缺少正文。')
    blocks, characters = [], 0
    for node in body:
        if node.tag == W + 'p':
            style = node.find(f'{W}pPr/{W}pStyle')
            heading = re.fullmatch(r'Heading([1-6])', style.get(W + 'val', ''), re.I) if style is not None else None
            value = _word_text(node)
            characters += len(value) + 1
            block = [f'h{heading[1]}' if heading else 'p', value]
        elif node.tag == W + 'tbl':
            rows = [['\n'.join(_word_text(p) for p in cell.iter(W + 'p')) for cell in row.findall(W + 'tc')]
                    for row in node.findall(W + 'tr')]
            characters += sum(len(cell) + 1 for row in rows for cell in row)
            block = ['table', rows]
        else:
            continue
        if characters > MAX_CHARACTERS:
            return {'blocks': blocks, 'clipped': True}
        blocks.append(block)
    return {'blocks': blocks}


def _column(reference):
    letters = re.match('[A-Z]+', reference)
    number = 0
    for letter in letters[0] if letters else '':
        number = 26 * number + ord(letter) - ord('A') + 1
    return number - 1


def _cell(cell, shared):
    kind, value = cell.get('t'), cell.findtext(S + 'v', '')
    if kind == 's':
        return shared[int(value)] if value.isdecimal() and int(value) < len(shared) else ''
    if kind == 'inlineStr':
        return ''.join(t.text or '' for t in cell.iter(S + 't'))
    if kind == 'b':
        return 'TRUE' if value == '1' else 'FALSE'
    formula = cell.findtext(S + 'f', '')
    return value or ('=' + formula if formula else '')


def _sheet(root, shared):
    rows, clipped = [], False
    for row in root.iter(S + 'row'):
        if len(rows) == MAX_ROWS:
            return rows, True
        values = []
        for cell in row.findall(S + 'c'):
            column = _column(cell.get('r', '')) if cell.get('r') else len(values)
            if not 0 <= column < MAX_COLUMNS:
                clipped = True
                continue
            values.extend([''] * (column + 1 - len(values)))
            values[column] = _cell(cell, shared)
        if values:
            rows.append([row.get('r', str(len(rows) + 1)), values])
    return rows, clipped


def _workbook(archive):
    file = 'xl/workbook.xml'
    sheets = _xml(archive, file).findall(f'{S}sheets/{S}sheet')
    parts = _parts(archive, file)
    try:
        strings = _xml(archive, 'xl/sharedStrings.xml')
        shared = [''.join(t.text or '' for t in item.iter(S + 't')) for item in strings.findall(S + 'si')]
    except KeyError:
        shared = []
    out, characters = [], 0
    for sheet in sheets[:MAX_SHEETS]:
        path = parts.get(sheet.get(R + 'id'))
        if not path or not path.startswith('xl/worksheets/'):
            continue
        rows, clipped = _sheet(_xml(archive, path), shared)
        keep = []
        for number, cells in rows:
            characters += sum(map(len, cells))
            if characters > MAX_CHARACTERS:
                clipped = True
                break
            keep.append([number, cells])
        out.append({'name': sheet.get('name', ''), 'rows': keep, 'clipped': clipped})
    return {'sheets': out, 'clipped': len(sheets) > MAX_SHEETS}


def _slides(archive):
    file = 'ppt/presentation.xml'
    parts = _parts(archive, file)
    out, characters = [], 0
    for slide in _xml(archive, file).findall(f'{P}sldIdLst/{P}sldId'):
        path = parts.get(slide.get(R + 'id'))
        if not path or not path.startswith('ppt/slides/'):
            raise ValueError('PPT 的页面路径无效。')
        lines = [''.join(t.text or '' for t in paragraph.iter(A + 't')) for paragraph in _xml(archive, path).iter(A + 'p')]
        characters += sum(map(len, lines))
        if characters > MAX_CHARACTERS:
            return {'slides': out, 'clipped': True}
        out.append([text for text in lines if text])
    return {'slides': out}


def document(suffix, raw):
    try:
        zip_entries(raw)
        with zipfile.ZipFile(io.BytesIO(raw)) as archive:
            read = {'.docx': _word, '.xlsx': _workbook, '.pptx': _slides}[suffix]
            return {'kind': suffix[1:], **read(archive)}
    except (zipfile.BadZipFile, XML.ParseError, KeyError, RuntimeError) as exc:
        raise ValueError('文件内容损坏或格式不受支持，可以另存为检查原件。') from exc
