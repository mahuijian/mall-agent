import React from 'react';

interface RichMessageContentProps {
  content: string;
  enableCitations?: boolean;
  maxCitationCount?: number;
  phantomCitations?: number[];
  selectedRefId?: number | null;
  onSelectCitation?: (refNum: number) => void;
  streaming?: boolean;
}

type BlockNode =
  | { type: 'code'; lang: string; code: string }
  | { type: 'heading'; level: number; text: string }
  | { type: 'blockquote'; lines: string[] }
  | { type: 'table'; headers: string[]; rows: string[][] }
  | { type: 'ul'; items: string[] }
  | { type: 'ol'; items: string[] }
  | { type: 'paragraph'; text: string };

function isTableSeparator(line: string): boolean {
  const trimmed = line.trim();
  if (!trimmed.includes('-')) return false;
  return /^\|?[\s:-]+(\|[\s:-]+)+\|?$/.test(trimmed);
}

function splitTableRow(line: string): string[] {
  const trimmed = line.trim().replace(/^\|/, '').replace(/\|$/, '');
  return trimmed.split('|').map((cell) => cell.trim());
}

function parseBlocks(markdown: string): BlockNode[] {
  const lines = markdown.replace(/\r\n/g, '\n').split('\n');
  const blocks: BlockNode[] = [];
  let i = 0;

  while (i < lines.length) {
    const line = lines[i];
    const trimmed = line.trim();

    if (!trimmed) {
      i++;
      continue;
    }

    const fenceMatch = trimmed.match(/^```([\w-]*)$/);
    if (fenceMatch) {
      const lang = fenceMatch[1] || '';
      const codeLines: string[] = [];
      i++;
      while (i < lines.length && !lines[i].trim().startsWith('```')) {
        codeLines.push(lines[i]);
        i++;
      }
      if (i < lines.length) i++;
      blocks.push({ type: 'code', lang, code: codeLines.join('\n') });
      continue;
    }

    const headingMatch = trimmed.match(/^(#{1,4})\s+(.+)$/);
    if (headingMatch) {
      blocks.push({
        type: 'heading',
        level: headingMatch[1].length,
        text: headingMatch[2],
      });
      i++;
      continue;
    }

    if (
      trimmed.includes('|') &&
      i + 1 < lines.length &&
      isTableSeparator(lines[i + 1])
    ) {
      const headers = splitTableRow(trimmed);
      const rows: string[][] = [];
      i += 2;
      while (i < lines.length && lines[i].trim().includes('|')) {
        rows.push(splitTableRow(lines[i]));
        i++;
      }
      blocks.push({ type: 'table', headers, rows });
      continue;
    }

    if (trimmed.startsWith('>')) {
      const quoteLines: string[] = [];
      while (i < lines.length && lines[i].trim().startsWith('>')) {
        quoteLines.push(lines[i].trim().replace(/^>\s?/, ''));
        i++;
      }
      blocks.push({ type: 'blockquote', lines: quoteLines });
      continue;
    }

    if (/^[-*•]\s+/.test(trimmed)) {
      const items: string[] = [];
      while (i < lines.length && /^[-*•]\s+/.test(lines[i].trim())) {
        items.push(lines[i].trim().replace(/^[-*•]\s+/, ''));
        i++;
      }
      blocks.push({ type: 'ul', items });
      continue;
    }

    if (/^\d+\.\s+/.test(trimmed)) {
      const items: string[] = [];
      while (i < lines.length && /^\d+\.\s+/.test(lines[i].trim())) {
        items.push(lines[i].trim().replace(/^\d+\.\s+/, ''));
        i++;
      }
      blocks.push({ type: 'ol', items });
      continue;
    }

    const paraLines: string[] = [line];
    i++;
    while (
      i < lines.length &&
      lines[i].trim() !== '' &&
      !lines[i].trim().startsWith('```') &&
      !/^(#{1,4})\s+/.test(lines[i].trim()) &&
      !lines[i].trim().startsWith('>') &&
      !/^[-*•]\s+/.test(lines[i].trim()) &&
      !/^\d+\.\s+/.test(lines[i].trim()) &&
      !(
        lines[i].trim().includes('|') &&
        i + 1 < lines.length &&
        isTableSeparator(lines[i + 1])
      )
    ) {
      paraLines.push(lines[i]);
      i++;
    }
    blocks.push({ type: 'paragraph', text: paraLines.join('\n') });
  }

  return blocks;
}

export const RichMessageContent: React.FC<RichMessageContentProps> = ({
  content,
  enableCitations = false,
  maxCitationCount = 0,
  phantomCitations = [],
  selectedRefId = null,
  onSelectCitation,
  streaming = false,
}) => {
  const renderInline = (text: string, keyPrefix: string): React.ReactNode => {
    const pattern = enableCitations
      ? /(`[^`]+`|\*\*[^*]+\*\*|\[\d+\])/g
      : /(`[^`]+`|\*\*[^*]+\*\*)/g;

    const tokens = text.split(pattern);

    return tokens.map((tok, idx) => {
      if (!tok) return null;
      const key = `${keyPrefix}-${idx}`;

      if (tok.startsWith('`') && tok.endsWith('`') && tok.length >= 2) {
        return (
          <code key={key} className="md-inline-code">
            {tok.slice(1, -1)}
          </code>
        );
      }

      if (tok.startsWith('**') && tok.endsWith('**') && tok.length >= 4) {
        return (
          <strong key={key} className="md-strong">
            {renderInline(tok.slice(2, -2), `${key}-b`)}
          </strong>
        );
      }

      if (enableCitations) {
        const citeMatch = tok.match(/^\[(\d+)\]$/);
        if (citeMatch) {
          const refNum = Number(citeMatch[1]);
          const isPhantom =
            phantomCitations.includes(refNum) ||
            (maxCitationCount > 0 && (refNum < 1 || refNum > maxCitationCount));
          const isSelected = selectedRefId === refNum;
          return (
            <button
              key={key}
              type="button"
              className={`cite-sup ${isPhantom ? 'phantom' : ''} ${
                isSelected ? 'selected' : ''
              }`}
              title={
                isPhantom
                  ? `越界引用 [${refNum}]`
                  : `点击定位引用资料 [${refNum}] 原文`
              }
              onClick={(e) => {
                e.stopPropagation();
                onSelectCitation?.(refNum);
              }}
            >
              {refNum}
            </button>
          );
        }
      }

      return <React.Fragment key={key}>{tok}</React.Fragment>;
    });
  };

  if (!content) {
    return streaming ? <span className="typing-cursor" /> : null;
  }

  const blocks = parseBlocks(content);

  return (
    <div className="md-root">
      {blocks.map((block, idx) => {
        const isLast = idx === blocks.length - 1;
        const cursor = streaming && isLast ? <span className="typing-cursor" /> : null;

        switch (block.type) {
          case 'heading': {
            const Tag = (`h${Math.min(block.level + 1, 5)}` as unknown) as 'h3';
            return (
              <Tag key={idx} className={`md-heading md-h${block.level}`}>
                {renderInline(block.text, `h-${idx}`)}
                {cursor}
              </Tag>
            );
          }

          case 'code':
            return (
              <div key={idx} className="md-code-wrap">
                {block.lang && <div className="md-code-lang">{block.lang}</div>}
                <pre className="md-code-pre">
                  <code>{block.code}</code>
                </pre>
                {cursor}
              </div>
            );

          case 'blockquote':
            return (
              <blockquote key={idx} className="md-quote">
                {block.lines.map((ln, lIdx) => (
                  <div key={lIdx}>{renderInline(ln, `q-${idx}-${lIdx}`)}</div>
                ))}
                {cursor}
              </blockquote>
            );

          case 'table':
            return (
              <div key={idx} className="md-table-wrap">
                <table className="md-table">
                  <thead>
                    <tr>
                      {block.headers.map((h, hIdx) => (
                        <th key={hIdx}>{renderInline(h, `th-${idx}-${hIdx}`)}</th>
                      ))}
                    </tr>
                  </thead>
                  <tbody>
                    {block.rows.map((row, rIdx) => (
                      <tr key={rIdx}>
                        {row.map((cell, cIdx) => (
                          <td key={cIdx}>
                            {renderInline(cell, `td-${idx}-${rIdx}-${cIdx}`)}
                          </td>
                        ))}
                      </tr>
                    ))}
                  </tbody>
                </table>
                {cursor}
              </div>
            );

          case 'ul':
            return (
              <ul key={idx} className="md-list">
                {block.items.map((it, itIdx) => (
                  <li key={itIdx}>
                    {renderInline(it, `ul-${idx}-${itIdx}`)}
                    {isLast && itIdx === block.items.length - 1 ? cursor : null}
                  </li>
                ))}
              </ul>
            );

          case 'ol':
            return (
              <ol key={idx} className="md-list md-list-ol">
                {block.items.map((it, itIdx) => (
                  <li key={itIdx}>
                    {renderInline(it, `ol-${idx}-${itIdx}`)}
                    {isLast && itIdx === block.items.length - 1 ? cursor : null}
                  </li>
                ))}
              </ol>
            );

          case 'paragraph':
          default:
            return (
              <p key={idx} className="md-para">
                {block.text.split('\n').map((line, lIdx, arr) => (
                  <React.Fragment key={lIdx}>
                    {renderInline(line, `p-${idx}-${lIdx}`)}
                    {lIdx < arr.length - 1 && <br />}
                  </React.Fragment>
                ))}
                {cursor}
              </p>
            );
        }
      })}
    </div>
  );
};
