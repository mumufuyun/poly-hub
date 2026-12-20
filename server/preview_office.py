"""Small read-only previews. Consume stdin only, never extract members or follow links."""
import csv
import io
import json
import posixpath
import re
import sys
import zipfile
from xml.etree import ElementTree

def text(node):
    return ''.join(t.text or '' for t in node.iterfind('.//{*}t'))

def paragraphs(root):
    return [s for p in root.iterfind('.//{*}p') if (s := text(p).strip())]

def table(rows):
    output = []
    for i, row in enumerate(rows):
        if i >= 500 or len(row) > 48 or any(len(c) > 10000 for c in row):
            raise ValueError('large table')
        output.append(row)
    return dict(kind='table', rows=output)

def worksheet(xml, page):
    sheets = xml('xl/workbook.xml').findall('{*}sheets/{*}sheet')
    sheet = sheets[page - 1]
    key = next(v for k, v in sheet.items() if k.endswith('}id'))
    rel = next(r for r in xml('xl/_rels/workbook.xml.rels') if r.get('Id') == key)
    dest = posixpath.normpath(posixpath.join('/xl', rel.get('Target'))).lstrip('/')
    if not dest.startswith('xl/worksheets/') or rel.get('TargetMode') == 'External':
        raise ValueError('unexpected worksheet')
    doc = xml(dest)
    try:
        shared = [text(si) for si in xml('xl/sharedStrings.xml')]
    except KeyError:
        shared = []
    def rows():
        for row in doc.iterfind('.//{*}sheetData/{*}row'):
            cells = []
            for cell in row.findall('{*}c'):
                col = 0
                for c in re.match('[A-Z]{0,4}', cell.get('r', '')).group():
                    col = col * 26 + ord(c) - 64
                if col > 48 or len(cells) >= 48:
                    raise ValueError('large sheet')
                cells.extend([''] * (col - len(cells) - 1))
                value = cell.findtext('{*}v', default='') or ''
                if cell.get('t') == 's':
                    value = shared[int(value)]
                elif cell.get('t') == 'inlineStr':
                    value = text(cell)
                elif not value and cell.find('{*}f') is not None:
                    value = '=' + (cell.findtext('{*}f') or '')
                cells.append(value)
            yield cells
    return dict(table(rows()), page=page, pages=len(sheets), label=sheet.get('name', ''))

def preview(data, ext, page):
    if ext in ('csv', 'tsv'):
        rows = csv.reader(io.StringIO(data.decode('utf-8-sig'), newline=''), delimiter=',' if ext == 'csv' else '\t')
        return table(rows)
    with zipfile.ZipFile(io.BytesIO(data)) as z:
        def xml(name):
            entry = z.getinfo(name)
            if entry.file_size > 4*1024*1024:
                raise ValueError('large entry')
            body = z.read(entry).decode('utf-8-sig')
            if '\0' in body or '<!DOCTYPE' in body or '<!ENTITY' in body:
                raise ValueError('unsupported XML')
            return ElementTree.fromstring(body)
        if ext == 'xlsx':
            return worksheet(xml, page)
        if ext == 'docx':
            blocks = paragraphs(xml('word/document.xml'))
            return dict(kind='text', data='\n\n'.join(blocks), label='正文')
        if ext == 'pptx':
            slides = xml('ppt/presentation.xml').findall('{*}sldIdLst/{*}sldId')
            key = next(v for k, v in slides[page - 1].items() if k.endswith('}id'))
            rel = next(r for r in xml('ppt/_rels/presentation.xml.rels') if r.get('Id') == key)
            dest = posixpath.normpath(posixpath.join('/ppt', rel.get('Target'))).lstrip('/')
            if not dest.startswith('ppt/slides/') or rel.get('TargetMode') == 'External':
                raise ValueError('unexpected slide')
            blocks = paragraphs(xml(dest))
            return dict(kind='text', data='\n\n'.join(blocks), label='幻灯片文字', page=page, pages=len(slides))
        raise ValueError('unsupported format')

if __name__ == '__main__':
    result = preview(sys.stdin.buffer.read(), sys.argv[1], int(sys.argv[2]))
    if result.get('data', 'ok') == '' or result.get('rows') == []:
        result = {'kind':'external'}
    body = json.dumps(result, ensure_ascii=False)
    print(body if len(body) <= 750000 else '{"kind":"external"}')
