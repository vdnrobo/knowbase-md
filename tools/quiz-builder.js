document.addEventListener("DOMContentLoaded", () => {
    "use strict";
    const field = name => document.getElementById(name);
    const id = prefix => `${prefix}-${globalThis.crypto?.randomUUID?.() || `${Date.now().toString(36)}-${Math.random().toString(36).slice(2)}`}`;
    const element = (tag, className, text) => {
        const node = document.createElement(tag);
        if (className) node.className = className;
        if (text !== undefined) node.textContent = text;
        return node;
    };
    const iconButton = (icon, title, action, className = "") => {
        const button = element("button", `reader-icon-button ${className}`);
        button.type = "button";
        button.title = title;
        button.setAttribute("aria-label", title);
        const image = element("img", "ui-icon");
        image.src = `../static/icons/${icon}.svg`;
        image.alt = "";
        button.append(image);
        button.addEventListener("click", action);
        return button;
    };
    let options = ["", ""];
    let correct = 0;
    let items = [{id: id("item"), text: ""}];
    let table = {headers: ["", "", ""], rows: Array.from({length: 3}, () => ["", "", ""]), align: ["left", "left", "left"]};
    field("checklist-id").value = id("checklist");

    const escapePipes = text => text.replace(/(\\*)\|/g,
        (match, slashes) => slashes.length % 2 ? match : `${slashes}\\|`);
    function mapInline(tokens, code, normal) {
        return tokens.map(token => {
            if (token.type === "codespan") return code(token.raw);
            if (!token.tokens) return normal(token.raw);
            let cursor = 0;
            let result = "";
            for (const child of token.tokens) {
                const start = token.raw.indexOf(child.raw, cursor);
                if (start < 0) return normal(token.raw);
                result += normal(token.raw.slice(cursor, start)) + mapInline([child], code, normal);
                cursor = start + child.raw.length;
            }
            return result + normal(token.raw.slice(cursor));
        }).join("");
    }
    function tableCell(text) {
        const value = text.trim().replace(/\r\n?|\n/g, "<br>");
        // Python-Markdown preserves escaped pipes inside code spans as literal backslashes.
        return mapInline(window.marked.Lexer.lexInline(value), raw => raw, escapePipes);
    }
    function tableMarkdown() {
        const line = cells => `| ${cells.join(" | ")} |`;
        return [line(table.headers.map(tableCell)),
            line(table.align.map(value => ({left: ":---", center: ":---:", right: "---:"}[value]))),
            ...table.rows.map(row => line(row.map(tableCell)))].join("\n") + "\n";
    }
    function tablePreview() {
        const scroll = element("div", "builder-table-scroll");
        const result = element("table", "builder-table-preview");
        const head = element("thead");
        const body = element("tbody");
        [table.headers, ...table.rows].forEach((cells, rowIndex) => {
            const row = element("tr");
            cells.forEach((text, column) => {
                const cell = element(rowIndex ? "td" : "th");
                cell.style.textAlign = table.align[column];
                if (!rowIndex) cell.scope = "col";
                cell.append(window.QuizBlocks.markdown(text, {breaks: true}));
                row.append(cell);
            });
            (rowIndex ? body : head).append(row);
        });
        result.append(head, body);
        scroll.append(result);
        return scroll;
    }
    function update() {
        const type = field("type").value;
        field("choices").hidden = type !== "choice";
        field("checklist").hidden = type !== "checklist";
        field("table-editor").hidden = type !== "table";
        field("question-field").hidden = type === "table";
        field("question-label").textContent = type === "checklist" ? "Заголовок (Markdown)" : "Вопрос (Markdown)";
        field("explanation-fields").hidden = type === "checklist" || type === "table";
        try {
            if (type === "table") {
                field("output").value = tableMarkdown();
                field("preview").replaceChildren(tablePreview());
            } else {
                const config = window.QuizBlocks.validate({type, question: field("question").value,
                    hint: type === "checklist" ? "" : field("hint").value,
                    answer: type === "checklist" ? "" : field("answer").value,
                    options, correct, id: field("checklist-id").value, items});
                field("output").value = "```quiz\n" + JSON.stringify(config, null, 2) + "\n```\n";
                field("preview").replaceChildren(window.QuizBlocks.render(config));
            }
            field("builder-status").textContent = "";
        } catch (error) {
            field("output").value = "";
            field("preview").replaceChildren();
            field("builder-status").textContent = error.message;
        }
        field("copy").disabled = field("download").disabled = !field("output").value;
    }
    function paintOptions() {
        field("options").replaceChildren();
        options.forEach((text, index) => {
            const row = element("div", "builder-option");
            const radio = element("input");
            radio.type = "radio";
            radio.name = "correct";
            radio.checked = correct === index;
            radio.setAttribute("aria-label", `Правильный ответ: вариант ${index + 1}`);
            radio.addEventListener("change", () => { correct = index; update(); });
            const input = element("input");
            input.value = text;
            input.maxLength = 4000;
            input.setAttribute("aria-label", `Вариант ${index + 1}`);
            input.addEventListener("input", () => { options[index] = input.value; update(); });
            const remove = iconButton("x", `Удалить вариант ${index + 1}`, () => {
                options.splice(index, 1);
                if (correct > index) correct--;
                else if (correct === index) correct = 0;
                paintOptions(); update();
            });
            remove.disabled = options.length <= 2;
            row.append(radio, input, remove);
            field("options").append(row);
        });
        field("add-option").disabled = options.length >= 10;
    }
    function paintItems() {
        field("checklist-items").replaceChildren();
        items.forEach((item, index) => {
            const row = element("div", "builder-checklist-item");
            const fields = element("div", "builder-item-fields");
            const label = element("label", "", `Пункт ${index + 1} (Markdown)`);
            const text = element("textarea");
            text.rows = 2;
            text.maxLength = 4000;
            text.value = item.text;
            text.addEventListener("input", () => { item.text = text.value; update(); });
            label.append(text);
            const idLabel = element("label", "", "ID пункта");
            const identifier = element("input");
            identifier.value = item.id;
            identifier.maxLength = 80;
            identifier.spellcheck = false;
            identifier.addEventListener("input", () => { item.id = identifier.value; update(); });
            idLabel.append(identifier);
            fields.append(label, idLabel);
            const controls = element("div", "builder-item-actions");
            const move = offset => {
                [items[index], items[index + offset]] = [items[index + offset], items[index]];
                paintItems(); update();
                field("checklist-items").children[index + offset].querySelector("textarea").focus();
            };
            const up = iconButton("chevron-left", `Переместить пункт ${index + 1} выше`, () => move(-1), "builder-item-up");
            const down = iconButton("chevron-left", `Переместить пункт ${index + 1} ниже`, () => move(1), "builder-item-down");
            const remove = iconButton("x", `Удалить пункт ${index + 1}`, () => { items.splice(index, 1); paintItems(); update(); });
            up.disabled = index === 0;
            down.disabled = index === items.length - 1;
            remove.disabled = items.length === 1;
            controls.append(up, down, remove);
            row.append(fields, controls);
            field("checklist-items").append(row);
        });
        field("add-item").disabled = items.length >= 100;
    }
    function paintTable() {
        const target = field("table-cells");
        target.replaceChildren();
        target.style.minWidth = `${Math.max(360, table.headers.length * 180)}px`;
        field("table-columns").value = table.headers.length;
        field("table-rows").value = table.rows.length;
        const head = element("thead");
        const header = element("tr");
        table.headers.forEach((text, column) => {
            const cell = element("th");
            cell.scope = "col";
            const input = element("input");
            input.value = text;
            input.maxLength = 4000;
            input.setAttribute("aria-label", `Заголовок столбца ${column + 1}`);
            input.addEventListener("input", () => { table.headers[column] = input.value; update(); });
            const align = element("select");
            align.setAttribute("aria-label", `Выравнивание столбца ${column + 1}`);
            for (const [value, label] of [["left", "Слева"], ["center", "По центру"], ["right", "Справа"]]) {
                const option = element("option", "", label);
                option.value = value;
                align.append(option);
            }
            align.value = table.align[column];
            align.addEventListener("change", () => { table.align[column] = align.value; update(); });
            cell.append(input, align);
            header.append(cell);
        });
        head.append(header);
        const body = element("tbody");
        table.rows.forEach((cells, rowIndex) => {
            const row = element("tr");
            cells.forEach((text, column) => {
                const cell = element("td");
                const input = element("textarea");
                input.rows = 2;
                input.maxLength = 4000;
                input.value = text;
                input.setAttribute("aria-label", `Строка ${rowIndex + 1}, столбец ${column + 1}`);
                input.addEventListener("input", () => { table.rows[rowIndex][column] = input.value; update(); });
                cell.append(input);
                row.append(cell);
            });
            body.append(row);
        });
        target.append(head, body);
    }
    function resizeTable() {
        const columns = Number(field("table-columns").value);
        const rows = Number(field("table-rows").value);
        if (!Number.isInteger(columns) || columns < 1 || columns > 12 || !Number.isInteger(rows) || rows < 1 || rows > 100) {
            field("builder-status").textContent = "Допустимо 1–12 столбцов и 1–100 строк данных.";
            field("copy").disabled = field("download").disabled = true;
            return;
        }
        const lost = table.headers.slice(columns).some(text => text.trim()) || table.rows.some((cells, index) =>
            cells.some((text, column) => (index >= rows || column >= columns) && text.trim()));
        if (lost && !window.confirm("Удалить заполненные строки или столбцы?")) { paintTable(); return; }
        table = {
            headers: Array.from({length: columns}, (_, column) => table.headers[column] || ""),
            align: Array.from({length: columns}, (_, column) => table.align[column] || "left"),
            rows: Array.from({length: rows}, (_, row) => Array.from({length: columns}, (_, column) => table.rows[row]?.[column] || "")),
        };
        paintTable(); update();
    }
    ["type", "question", "hint", "answer", "checklist-id"].forEach(name => field(name).addEventListener("input", update));
    ["table-columns", "table-rows"].forEach(name => field(name).addEventListener("change", resizeTable));
    field("add-option").addEventListener("click", () => { if (options.length < 10) options.push(""); paintOptions(); update(); });
    field("add-item").addEventListener("click", () => { if (items.length < 100) items.push({id: id("item"), text: ""}); paintItems(); update(); });
    field("copy").addEventListener("click", async () => {
        let success = false;
        try { if (navigator.clipboard?.writeText) { await navigator.clipboard.writeText(field("output").value); success = true; } } catch { /* Use selection. */ }
        if (!success) {
            field("output").focus(); field("output").select();
            try { success = document.execCommand("copy"); } catch { /* Keep selected text. */ }
        }
        field("builder-status").textContent = success ? "Скопировано." : "Текст выделен.";
    });
    field("download").addEventListener("click", () => {
        const url = URL.createObjectURL(new Blob([field("output").value], {type: "text/markdown;charset=utf-8"}));
        const link = document.createElement("a");
        link.href = url;
        link.download = field("type").value === "table" ? "table.md" : "self-check.md";
        document.body.append(link); link.click(); link.remove(); setTimeout(() => URL.revokeObjectURL(url), 1000);
    });
    field("load").addEventListener("click", () => {
        try {
            const text = field("import").value.trim();
            const tableSource = mapInline(window.marked.Lexer.lexInline(text), escapePipes, raw => raw);
            const tokens = window.marked.lexer(tableSource).filter(token => token.type !== "space");
            if (tokens.length === 1 && tokens[0].type === "table") {
                const token = tokens[0];
                if (!token.rows.length || token.rows.length > 100 || token.header.length > 12) throw new Error("Нужно 1–12 столбцов и 1–100 строк данных.");
                const cell = value => {
                    if (value.text.length > 4000) throw new Error("Максимум 4000 символов в ячейке.");
                    return value.text.replace(/<br\s*\/?>/gi, "\n");
                };
                table = {headers: token.header.map(cell), rows: token.rows.map(row => row.map(cell)), align: token.align.map(value => value || "left")};
                field("type").value = "table";
                paintTable(); update(); return;
            }
            const raw = text.replace(/^(`{3,}|~{3,})quiz\s*\n/, "").replace(/\n(`{3,}|~{3,})\s*$/, "");
            const value = window.QuizBlocks.validate(JSON.parse(raw));
            ["type", "question", "hint", "answer"].forEach(name => { field(name).value = value[name]; });
            options = value.options || ["", ""]; correct = value.correct || 0;
            if (value.type === "checklist") {
                field("checklist-id").value = value.id;
                items = value.items;
            }
            paintOptions(); paintItems(); update();
        } catch (error) { field("builder-status").textContent = `Не удалось открыть блок: ${error.message}`; }
    });
    paintOptions(); paintItems(); paintTable(); update();
});
