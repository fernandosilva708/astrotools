/**
 * i18n.js - Simple translation engine for AstroTools
 */

function getLanguage() {
    return localStorage.getItem('language') || navigator.language.split('-')[0] || 'pt';
}

function setLanguage(lang) {
    if (TRANSLATIONS[lang]) {
        localStorage.setItem('language', lang);
        applyTranslations();
        document.documentElement.lang = lang;
        location.reload();
    }
}

function t(key, vars) {
    const lang = getLanguage();
    let value = (TRANSLATIONS[lang] && TRANSLATIONS[lang][key]) || key;
    // Interpolação opcional: o segundo argumento (objecto) substitui os
    // marcadores {nome} presentes no valor traduzido.
    if (vars && typeof vars === "object") {
        value = value.replace(/\{(\w+)\}/g, (match, name) =>
            Object.prototype.hasOwnProperty.call(vars, name) ? String(vars[name]) : match
        );
    }
    return value;
}

function applyTranslations() {
    const lang = getLanguage();
    const texts = TRANSLATIONS[lang] || TRANSLATIONS['pt'];
    
    document.querySelectorAll('[data-i18n]').forEach(el => {
        const key = el.getAttribute('data-i18n');
        if (texts[key]) {
            if (el.tagName === 'INPUT' && (el.type === 'placeholder' || el.getAttribute('placeholder'))) {
                el.placeholder = texts[key];
            } else if (el.tagName === 'TEXTAREA' && el.getAttribute('placeholder')) {
                el.placeholder = texts[key];
            } else if (el.tagName === 'OPTGROUP' || el.tagName === 'OPTION') {
                el.text = texts[key];
            } else {
                // Preservar elementos filhos (como inputs dentro de labels)
                // Procura o primeiro nó de texto
                let textNode = Array.from(el.childNodes).find(node => node.nodeType === Node.TEXT_NODE);
                if (textNode) {
                    textNode.textContent = texts[key];
                } else {
                    // Se não houver nó de texto, insere no início
                    el.prepend(document.createTextNode(texts[key]));
                }
            }
        }
    });

    // Variantes de atributo: data-i18n-aria-label / data-i18n-title /
    // data-i18n-alt traduzem atributos de acessibilidade sem tocar no texto.
    const attrMap = {
        'data-i18n-aria-label': 'aria-label',
        'data-i18n-title': 'title',
        'data-i18n-alt': 'alt',
    };
    Object.entries(attrMap).forEach(([dataAttr, attr]) => {
        document.querySelectorAll(`[${dataAttr}]`).forEach(el => {
            const key = el.getAttribute(dataAttr);
            if (texts[key]) {
                el.setAttribute(attr, texts[key]);
            }
        });
    });
}

// Troca de idioma por delegação de eventos (R2-2: substitui onclick inline).
// Os links do seletor de idioma usam data-lang="xx" em vez de onclick.
document.addEventListener('click', (event) => {
    const link = event.target.closest('a[data-lang]');
    if (link) {
        event.preventDefault();
        setLanguage(link.getAttribute('data-lang'));
    }
});

// Initial application
document.addEventListener('DOMContentLoaded', () => {
    applyTranslations();
    document.documentElement.lang = getLanguage();
});
