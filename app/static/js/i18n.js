/**
 * i18n.js - Simple translation engine for AstroTools
 */

// Idiomas suportados pela aplicação (mesmos 5 locales de translations.js).
// Qualquer outro valor (localStorage ou navigator.language) recua para PT,
// evitando que t() devolva a chave crua em browsers com locale não suportado.
const SUPPORTED_LANGUAGES = ['pt', 'en', 'fr', 'it', 'de'];

function getLanguage() {
    const stored = localStorage.getItem('language');
    if (stored && SUPPORTED_LANGUAGES.includes(stored)) {
        return stored;
    }
    const browser = (navigator.language || '').split('-')[0].toLowerCase();
    return SUPPORTED_LANGUAGES.includes(browser) ? browser : 'pt';
}

function setLanguage(lang) {
    if (SUPPORTED_LANGUAGES.includes(lang) && TRANSLATIONS[lang]) {
        localStorage.setItem('language', lang);
        applyTranslations();
        document.documentElement.lang = lang;
        location.reload();
    }
}

function t(key, vars) {
    const lang = getLanguage();
    const locale = TRANSLATIONS[lang] || TRANSLATIONS['pt'] || {};
    let value = locale[key] || (TRANSLATIONS['pt'] && TRANSLATIONS['pt'][key]) || key;
    // Fallback opcional como string (segundo argumento): quando a chave não
    // existe no locale ativo, mostra o fallback em vez da própria chave.
    // É o mecanismo esperado por telescopius.js, por exemplo.
    if (typeof vars === "string") {
        return value === key ? vars : value;
    }
    // Interpolação opcional: o segundo argumento (objecto) substitui os
    // marcadores {nome} presentes no valor traduzido.
    if (vars && typeof vars === "object") {
        value = value.replace(/\{(\w+)\}/g, (match, name) =>
            Object.prototype.hasOwnProperty.call(vars, name) ? String(vars[name]) : match
        );
    }
    return value;
}

// Traduz uma chave para o elemento, interpolando as variáveis opcionais
// do atributo data-i18n-vars (JSON) nos marcadores {nome} do valor.
function translateKey(el, key, texts) {
    let value = texts[key];
    const varsAttr = el.getAttribute('data-i18n-vars');
    if (varsAttr) {
        try {
            value = t(key, JSON.parse(varsAttr));
        } catch (e) {
            value = texts[key];
        }
    }
    return value;
}

function applyTranslations() {
    const lang = getLanguage();
    const texts = TRANSLATIONS[lang] || TRANSLATIONS['pt'];
    
    document.querySelectorAll('[data-i18n]').forEach(el => {
        const key = el.getAttribute('data-i18n');
        if (texts[key]) {
            const value = translateKey(el, key, texts);
            if (el.tagName === 'INPUT' && (el.type === 'placeholder' || el.getAttribute('placeholder'))) {
                el.placeholder = value;
            } else if (el.tagName === 'TEXTAREA' && el.getAttribute('placeholder')) {
                el.placeholder = value;
            } else if (el.tagName === 'OPTGROUP' || el.tagName === 'OPTION') {
                el.text = value;
            } else {
                // Preservar elementos filhos (como inputs dentro de labels)
                // Procura o primeiro nó de texto
                let textNode = Array.from(el.childNodes).find(node => node.nodeType === Node.TEXT_NODE);
                if (textNode) {
                    textNode.textContent = value;
                } else {
                    // Se não houver nó de texto, insere no início
                    el.prepend(document.createTextNode(value));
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
                el.setAttribute(attr, translateKey(el, key, texts));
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
