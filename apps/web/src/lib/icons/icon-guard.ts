/**
 * Inline, synchronous <head> script that sets .icons-pending before the body
 * paints, so a Material Symbols ligature is never shown as its own name
 * ("dashboard", "qr_code_scanner") while the icon font is still loading.
 * globals.css hides .material-symbols-outlined under that class.
 *
 * It POLLS rather than awaiting document.fonts.load(): this runs before the
 * icon stylesheet has been fetched, so no face is declared yet, nothing
 * matches, and load() resolves at once.
 *
 * document.fonts.check() alone is not enough either, and relying on it
 * was a bug: per the CSS Font Loading spec, check() returns TRUE when no
 * face for the family is declared yet ("nothing needs loading"). The guard
 * was released on its very first poll, before the stylesheet arrived. The
 * names stayed hidden only while the browser's own display=block period
 * lasted (about 3s), and showed as words on any connection slower than
 * that. The guard therefore waits until a face for the family is DECLARED
 * and LOADED.
 *
 * It still releases after five seconds: a font that never arrives must not
 * leave the UI permanently without icons.
 */
export const ICON_GUARD_TIMEOUT_MS = 5000;

export const ICON_GUARD_SCRIPT = `(function(){var d=document.documentElement,fs=document.fonts,F='24px "Material Symbols Outlined"',t0=Date.now(),done=false,asked=false;d.classList.add('icons-pending');function show(){if(done)return;done=true;d.classList.remove('icons-pending')}if(!fs||!fs.check){show();return}function ready(){if(!fs.forEach)return fs.check(F);var declared=false,loaded=false;fs.forEach(function(f){if(f.family.indexOf('Material Symbols Outlined')!==-1){declared=true;if(f.status==='loaded')loaded=true}});if(declared&&!asked){asked=true;try{fs.load(F)}catch(e){}}return declared&&loaded&&fs.check(F)}(function poll(){if(done)return;if(ready())return show();if(Date.now()-t0>${ICON_GUARD_TIMEOUT_MS})return show();setTimeout(poll,100)})()})();`;
