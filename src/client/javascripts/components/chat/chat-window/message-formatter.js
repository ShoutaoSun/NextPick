export class MessageFormatter {
    static escapeHtml(text) {
        return String(text ?? '')
            .replace(/&/g, '&amp;')
            .replace(/</g, '&lt;')
            .replace(/>/g, '&gt;');
    }

    static formatInline(escapedText) {
        return escapedText
            .replace(/`([^`]+)`/g, '<code class="md-code">$1</code>')
            .replace(/\*\*(.+?)\*\*/g, '<strong>$1</strong>')
            .replace(/(^|[^\w*])\*([^\s*](?:.*?[^\s*])?)\*(?!\*)/g, '$1<em>$2</em>')
            .replace(/([₹¥]\s*\d+(?:,\d{3})*(?:\.\d+)?)/g, '<span class="price">$1</span>');
    }

    static parseTableRow(line) {
        const trimmed = line.trim();
        if (!trimmed.includes('|')) return null;
        const inner = trimmed.replace(/^\|/, '').replace(/\|$/, '');
        return inner.split('|').map((cell) => cell.trim());
    }

    static isTableSeparator(line) {
        const cells = MessageFormatter.parseTableRow(line);
        if (!cells || !cells.length) return false;
        return cells.every((cell) => /^:?-{2,}:?$/.test(cell));
    }

    static formatMessage(message) {
        const normalized = MessageFormatter.escapeHtml(message).replace(/\r\n?/g, '\n');
        const lines = normalized.split('\n');
        const blocks = [];
        let index = 0;

        while (index < lines.length) {
            const line = lines[index];
            const trimmed = line.trim();

            if (!trimmed) {
                index += 1;
                continue;
            }

            // Markdown table: header row + separator row
            if (
                index + 1 < lines.length &&
                MessageFormatter.parseTableRow(line) &&
                MessageFormatter.isTableSeparator(lines[index + 1])
            ) {
                const headers = MessageFormatter.parseTableRow(line);
                index += 2;
                const rows = [];
                while (index < lines.length) {
                    const rowCells = MessageFormatter.parseTableRow(lines[index]);
                    if (!rowCells || !lines[index].trim()) break;
                    rows.push(rowCells);
                    index += 1;
                }
                const thead = `<thead><tr>${headers.map((cell) => `<th>${MessageFormatter.formatInline(cell)}</th>`).join('')}</tr></thead>`;
                const tbody = rows.length
                    ? `<tbody>${rows.map((row) => `<tr>${headers.map((_, colIdx) => `<td>${MessageFormatter.formatInline(row[colIdx] ?? '')}</td>`).join('')}</tr>`).join('')}</tbody>`
                    : '';
                blocks.push(`<div class="md-table-wrap"><table class="md-table">${thead}${tbody}</table></div>`);
                continue;
            }

            // Headings (# .. ####)
            const headingMatch = trimmed.match(/^(#{1,4})\s+(.+)$/);
            if (headingMatch) {
                const level = Math.min(4, Math.max(3, headingMatch[1].length + 1));
                blocks.push(`<h${level} class="md-heading">${MessageFormatter.formatInline(headingMatch[2])}</h${level}>`);
                index += 1;
                continue;
            }

            // Unordered list (- item or * item)
            if (/^[-*]\s+/.test(trimmed)) {
                const items = [];
                while (index < lines.length && /^[-*]\s+/.test(lines[index].trim())) {
                    items.push(`<li>${MessageFormatter.formatInline(lines[index].trim().replace(/^[-*]\s+/, ''))}</li>`);
                    index += 1;
                }
                blocks.push(`<ul class="md-list">${items.join('')}</ul>`);
                continue;
            }

            // Ordered list (1. item)
            if (/^\d+\.\s+/.test(trimmed)) {
                const items = [];
                while (index < lines.length && /^\d+\.\s+/.test(lines[index].trim())) {
                    items.push(`<li>${MessageFormatter.formatInline(lines[index].trim().replace(/^\d+\.\s+/, ''))}</li>`);
                    index += 1;
                }
                blocks.push(`<ol class="md-list">${items.join('')}</ol>`);
                continue;
            }

            // Paragraph (consume consecutive plain lines)
            const paraLines = [];
            while (index < lines.length) {
                const current = lines[index];
                const curTrim = current.trim();
                if (!curTrim) break;
                if (/^(#{1,4}\s+|[-*]\s+|\d+\.\s+)/.test(curTrim)) break;
                if (
                    index + 1 < lines.length &&
                    MessageFormatter.parseTableRow(current) &&
                    MessageFormatter.isTableSeparator(lines[index + 1])
                ) {
                    break;
                }
                paraLines.push(MessageFormatter.formatInline(curTrim));
                index += 1;
            }
            blocks.push(`<p>${paraLines.join('<br>')}</p>`);
        }

        return blocks.join('');
    }

    static formatTimestamp(date) {
        return date.toLocaleTimeString('zh-CN', {
            hour: '2-digit',
            minute: '2-digit',
            hour12: false
        });
    }
}
