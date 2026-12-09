(() => {
    "use strict";

    let sequence = 0;
    const scriptURL = document.currentScript?.src || new URL("/static/quiz.js", location.href).href;
    const el = (tag, className, text) => {
        const node = document.createElement(tag);
        if (className) node.className = className;
        if (text !== undefined) node.textContent = text;
        return node;
    };
    function validate(value) {
        if (!value || !["choice", "exercise", "checklist"].includes(value.type)) throw new Error("Выберите тип задания.");
        const result = {type: value.type};
        for (const key of ["question", "hint", "answer"]) {
            const text = value[key] ?? "";
            if (typeof text !== "string" || text.length > 16000) throw new Error("Проверьте текст задания.");
            result[key] = text.trim();
        }
        if (!result.question) throw new Error("Укажите вопрос.");
        if (result.type === "checklist") {
            const validId = id => typeof id === "string" && /^[A-Za-z0-9][A-Za-z0-9_-]{0,79}$/.test(id);
            if (!validId(value.id)) throw new Error("ID чек-листа: 1–80 латинских букв, цифр, дефисов или подчёркиваний.");
            if (!Array.isArray(value.items) || value.items.length < 1 || value.items.length > 100) {
                throw new Error("В чек-листе должно быть от 1 до 100 пунктов.");
            }
            const ids = new Set();
            result.id = value.id;
            result.items = value.items.map(item => {
                if (!item || !validId(item.id) || ids.has(item.id)) throw new Error("ID пунктов должны быть корректными и не повторяться.");
                if (typeof item.text !== "string" || !item.text.trim() || item.text.length > 4000) {
                    throw new Error("Заполните пункты чек-листа: максимум 4000 символов каждый.");
                }
                ids.add(item.id);
                return {id: item.id, text: item.text.trim()};
            });
        }
        if (result.type === "choice") {
            if (!Array.isArray(value.options) || value.options.length < 2 || value.options.length > 10
                || value.options.some(item => typeof item !== "string" || !item.trim() || item.length > 4000)) {
                throw new Error("Нужно от 2 до 10 непустых вариантов ответа.");
            }
            if (!Number.isInteger(value.correct) || value.correct < 0 || value.correct >= value.options.length) {
                throw new Error("Отметьте правильный ответ.");
            }
            result.options = value.options.map(item => item.trim());
            result.correct = value.correct;
        }
        return result;
    }
    function markdown(text, {breaks = false} = {}) {
        const node = el("div", "quiz-text");
        if (window.marked && window.DOMPurify) {
            const renderer = new window.marked.Renderer();
            renderer.html = token => {
                const escaped = el("span", "", token.text);
                return escaped.innerHTML;
            };
            const output = window.marked.parse(text, {renderer, async: false, breaks});
            node.append(window.DOMPurify.sanitize(output, {
                RETURN_DOM_FRAGMENT: true,
                ALLOWED_TAGS: ["p", "br", "hr", "strong", "em", "del", "s", "code", "pre", "blockquote", "ul", "ol", "li", "a", "table", "thead", "tbody", "tr", "th", "td", "h1", "h2", "h3", "h4", "h5", "h6"],
                ALLOWED_ATTR: ["href", "title", "class", "start"],
                ALLOW_DATA_ATTR: false,
                ALLOW_ARIA_ATTR: false,
            }));
            node.querySelectorAll("a[href]").forEach(link => {
                const href = link.getAttribute("href");
                if (/[\u0000-\u001f\\]/.test(href) || /^\/\//.test(href) || !/^(?:https?:|mailto:|[^:]*$)/i.test(href)) link.removeAttribute("href");
            });
        } else {
            node.append(el("p", "", text));
        }
        return node;
    }
    function details(label, content, className) {
        const node = el("details", className);
        node.append(el("summary", "", label), content);
        return node;
    }
    function checklist(root, config, persist, renderedItems) {
        const article = root.closest(".article-body[data-article-url]")?.dataset.articleUrl || location.pathname;
        const storageKey = `knowbase.checklist.v1:${article}:${config.id}`;
        const checked = new Set();
        const storageStatus = el("p", "checklist-storage-status");
        storageStatus.setAttribute("role", "status");
        storageStatus.hidden = true;
        const storageError = () => {
            storageStatus.textContent = "Не удалось сохранить отметки в браузере. После перезагрузки они могут исчезнуть.";
            storageStatus.hidden = false;
        };
        if (persist) {
            try {
                const saved = JSON.parse(localStorage.getItem(storageKey) || "null");
                if (saved?.version === 1 && Array.isArray(saved.checked)) {
                    config.items.forEach(item => { if (saved.checked.includes(item.id)) checked.add(item.id); });
                }
            } catch { storageError(); }
        }
        const progress = el("p", "checklist-progress");
        progress.setAttribute("role", "status");
        const update = (save) => {
            progress.textContent = `Выполнено: ${checked.size} из ${config.items.length}`;
            if (persist && save) {
                try {
                    localStorage.setItem(storageKey, JSON.stringify({version: 1, checked: [...checked]}));
                    storageStatus.hidden = true;
                } catch { storageError(); }
            }
        };
        const list = el("ul", "checklist-items");
        const inputs = [];
        config.items.forEach((item, index) => {
            const row = el("li", "checklist-item");
            const input = el("input");
            const text = renderedItems[index] || markdown(item.text);
            text.classList.add("checklist-text");
            text.id = `checklist-item-${++sequence}`;
            input.type = "checkbox";
            input.checked = checked.has(item.id);
            input.dataset.checklistItem = item.id;
            input.setAttribute("aria-labelledby", text.id);
            input.addEventListener("change", () => {
                if (input.checked) checked.add(item.id); else checked.delete(item.id);
                row.classList.toggle("is-complete", input.checked);
                update(true);
            });
            text.addEventListener("click", event => {
                if (!event.target.closest("a, button, pre, input, summary") && !window.getSelection()?.toString()) input.click();
            });
            row.classList.toggle("is-complete", input.checked);
            row.append(input, text);
            list.append(row);
            inputs.push(input);
        });
        const actions = el("div", "quiz-actions checklist-actions");
        const reset = el("button", "reader-command");
        reset.type = "button";
        const icon = el("img", "ui-icon");
        icon.src = new URL("icons/rotate-ccw.svg", scriptURL).href;
        icon.alt = "";
        reset.append(icon, document.createTextNode("Сбросить отметки"));
        reset.addEventListener("click", () => {
            checked.clear();
            inputs.forEach(input => {
                input.checked = false;
                input.closest(".checklist-item").classList.remove("is-complete");
            });
            update(true);
        });
        actions.append(reset);
        root.append(list, progress, actions, storageStatus);
        update(false);
    }
    function enhance(root, config, {persist = false} = {}) {
        if (root.dataset.quizReady) return;
        config = validate(config);
        const question = root.querySelector(".quiz-question") || markdown(config.question);
        question.classList.add("quiz-question");
        const rendered = {};
        for (const key of ["hint", "answer"]) {
            rendered[key] = root.querySelector(`.quiz-${key} .quiz-text`);
        }
        const renderedItems = Array.from(root.querySelectorAll(".checklist-items > .checklist-item > .checklist-text"));
        root.dataset.quizReady = "true";
        root.replaceChildren(el("p", "quiz-label", {choice: "Вопрос", exercise: "Задание", checklist: "Чек-лист"}[config.type]), question);
        if (config.type === "checklist") checklist(root, config, persist, renderedItems);
        const inputs = [];
        const result = el("p", "quiz-result");
        result.setAttribute("role", "status");
        result.hidden = true;
        if (config.type === "choice") {
            const options = el("fieldset", "quiz-options");
            const legend = el("legend", "visually-hidden", question.textContent.trim());
            options.append(legend);
            const name = `quiz-${++sequence}`;
            config.options.forEach((text, index) => {
                const label = el("label", "quiz-option");
                const input = document.createElement("input");
                input.type = "radio";
                input.name = name;
                input.value = String(index);
                label.append(input, el("span", "", text));
                options.append(label);
                inputs.push(input);
            });
            const actions = el("div", "quiz-actions");
            const check = el("button", "reader-command", "Проверить");
            const reset = el("button", "reader-command", "Повторить");
            check.type = reset.type = "button";
            check.addEventListener("click", () => {
                const chosen = inputs.find(input => input.checked);
                result.hidden = false;
                result.classList.remove("is-correct", "is-incorrect");
                if (!chosen) {
                    result.textContent = "Ответ не выбран.";
                    return;
                }
                const correct = Number(chosen.value) === config.correct;
                result.textContent = correct ? "Верно." : "Неверно. Можно попробовать ещё раз.";
                result.classList.add(correct ? "is-correct" : "is-incorrect");
            });
            reset.addEventListener("click", () => {
                inputs.forEach(input => { input.checked = false; });
                root.querySelectorAll("details").forEach(item => { item.open = false; });
                result.hidden = true;
                result.textContent = "";
                inputs[0].focus();
            });
            actions.append(check, reset);
            root.append(options, actions, result);
        }
        if (config.hint) root.append(details("Подсказка", rendered.hint || markdown(config.hint), "quiz-hint"));
        if (config.answer || config.type === "choice") {
            const answer = rendered.answer || markdown(config.answer);
            if (!rendered.answer && config.type === "choice") answer.prepend(el("p", "quiz-correct-option", config.options[config.correct]));
            root.append(details("Ответ", answer, "quiz-answer"));
        }
    }
    function render(config) {
        const root = el("section", "quiz-block");
        enhance(root, validate(config));
        return root;
    }
    window.QuizBlocks = {validate, render, enhance, markdown};
    document.addEventListener("DOMContentLoaded", () => {
        document.querySelectorAll("[data-quiz-config]").forEach(root => {
            try {
                enhance(root, JSON.parse(root.dataset.quizConfig), {persist: true});
            } catch {
                root.replaceChildren(el("p", "content-warning", "Блок самопроверки настроен неверно."));
            }
        });
    });
})();
