import React from 'react';

const labels = { docling: 'Docling', markitdown: 'MarkItDown', pypdf: 'pypdf' };

export function parserLabel(parser) {
  return labels[parser || 'pypdf'];
}

export function PdfParserSelect({ value, onChange }) {
  return <label className="validation-option">PDF parser
    <select value={value} onChange={event => onChange(event.target.value)}>
      {Object.entries(labels).map(([key, label]) => <option key={key} value={key}>{label}</option>)}
    </select>
  </label>;
}
