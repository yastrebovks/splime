"""Pinned axe 4.14.1 CSSOM transport under the unchanged Personal CSP.

The upstream detached-document factory inserts inline STYLE elements, which
inherit style-src 'self' and are blocked. Only that parser transport is changed:
constructable sheets parse import-free CSS without applying a style. Raw imports
reuse only an exact body match of one already loaded same-origin native sheet.
All rules, preload options and source/root/priority metadata remain upstream.
"""
from pathlib import Path
from copy import deepcopy


FACTORY = '''ug=function(u){if(u)return function(e){var t=e.data,r=e.isCrossOrigin,r=void 0!==r&&r,n=e.shadowId,a=e.root,o=e.priority,e=e.isLink,e=void 0!==e&&e,i=u.createElement("style");return e?(e=u.createTextNode('@import "'.concat(t.href,'"')),i.appendChild(e)):i.appendChild(u.createTextNode(t)),u.head.appendChild(i),{sheet:i.sheet,isCrossOrigin:r,shadowId:n,root:a,priority:o}};throw new Error("axe.utils.getStyleSheetFactory should be invoked with an argument")}'''

# Upstream fetches imported CSS before recursing, so multi-level imports reach
# this factory unparsed. A constructable sheet would drop them: reuse the native
# loaded sheet only with an unambiguous exact source match, preserving its href
# and import/media relationships. Never flatten or silently drop an import.
COMPATIBLE_FACTORY = r'''ug=function(u){
 if(!u)throw new Error("axe CSSOM document is required");
 return function(e){
  var t=e.data,r=e.isCrossOrigin===undefined?false:e.isCrossOrigin;
  if(e.isLink||typeof t!=="string"){axe._splCspFailure="axe CSP adapter requires resolved import-free CSS";throw new Error(axe._splCspFailure)}
  if(/@import\b/i.test(t)||/@[^;{}]*\\/.test(t)){
   var matches=axe._splLoadedCssom&&axe._splLoadedCssom.get(t);
   if(!matches||matches.size!==1){axe._splCspFailure="axe CSP adapter requires an unambiguous loaded same-origin CSSOM for imports";throw new Error(axe._splCspFailure)}
   return{sheet:matches.values().next().value,isCrossOrigin:r,shadowId:e.shadowId,root:e.root,priority:e.priority};
  }
  if(typeof CSSStyleSheet!=="function"||typeof CSSStyleSheet.prototype.replaceSync!=="function"){axe._splCspFailure="axe CSP adapter requires synchronous CSSOM parsing";throw new Error(axe._splCspFailure)}
  var s;try{s=new CSSStyleSheet();s.replaceSync(t)}catch(error){axe._splCspFailure="axe CSP adapter CSSOM parsing failed";throw error}
  return{sheet:s,isCrossOrigin:r,shadowId:e.shadowId,root:e.root,priority:e.priority};
 }
}'''


def axe_source(path):
    source = Path(path).read_text()
    if not source.startswith('/*! axe v4.14.1\n') or source.count(FACTORY) != 1:
        raise ValueError('Review the pinned axe version and exact CSSOM factory before adapting it.')
    return source.replace(FACTORY, COMPATIBLE_FACTORY)


def run_axe(page, path, *, rules=None, options=None):
    """Run the unchanged WCAG default or explicit options; transport fails closed.

    Upstream catches preload errors and can return incomplete results. Inspect
    the adapter failure separately so an unsupported transport cannot pass.
    options=None preserves the original WCAG tags; explicit options={} uses
    axe defaults (ALL rules). Copy options so caller-owned nested rules stay
    independent. Optional rules merge into that copy for controlled fixtures.
    """
    run_options = deepcopy({'runOnly': {'type': 'tag', 'values': ['wcag2a', 'wcag2aa', 'wcag21aa']}} if options is None else options)
    if rules:
        run_options['rules'] = {**run_options.get('rules', {}), **deepcopy(rules)}
    page.evaluate(axe_source(path))
    return page.evaluate("""async options=>{
        // Snapshot already-loaded same-origin sheets. Fetch only their existing
        // static URLs to compare exact source bodies with upstream XHR input.
        // Native CSSOM is read-only; no stylesheet or product DOM is modified.
        const seen=new Set(),loaded=new Map();
        async function collect(sheet){
            if(seen.has(sheet))return;seen.add(sheet);
            const entries=Array.from(sheet.cssRules);
            if(sheet.href){
                const url=new URL(sheet.href,document.baseURI);
                if(url.origin!==location.origin||url.username||url.password)throw new Error('axe CSP adapter requires same-origin loaded CSSOM');
                const response=await fetch(url.href,{credentials:'same-origin',mode:'same-origin',cache:'force-cache'});
                if(!response.ok)throw new Error('axe CSP adapter could not read loaded stylesheet');
                const text=await response.text();
                if(!loaded.has(text))loaded.set(text,new Set());loaded.get(text).add(sheet);
            }
            for(const rule of entries)if(rule.type===CSSRule.IMPORT_RULE){
                if(!rule.styleSheet)throw new Error('axe CSP adapter requires completed imported CSSOM');
                await collect(rule.styleSheet);
            }
        }
        for(const sheet of document.styleSheets)await collect(sheet);
        axe._splLoadedCssom=loaded;
        const result=await axe.run(document,options);
        if(axe._splCspFailure)throw new Error(axe._splCspFailure);
        return result;
    }""", run_options)
