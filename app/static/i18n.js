const T = {
  pt: {
    bench: 'Bancada', running: 'Em andamento', recent: 'Recentes', history: 'Histórico', back: 'Bancada',
    new: 'Novo', seeall: 'Marcar como vistos', livenow: 'Ao vivo', rev0: 'sem revisões', rev1: '1 revisão', revs: '{n} revisões', notime: 'tempo não registrado', sinceT: '{t} desde {d}', noname: 'Sem nome', no3d: 'Sem cópia 3D deste modelo',
    worktime: 'Tempo de criação', worktimeWhy: 'Tempo em que os agentes trabalharam neste modelo, somando todas as vezes. Para quando ninguém mexe por 5 minutos.', reviews: 'Revisões', reviewsWhy: 'Quantas vezes o modelo voltou a ser trabalhado ou foi olhado por um revisor depois de entregue.', made: 'Criado em', lastwork: 'Último trabalho',
    today: 'Hoje', yesterday: 'Ontem', hsearch: 'Buscar modelo ou agente', mods: 'modelos', mods1: 'modelo', found: 'Encontrados: {n}', nohit: 'Nada encontrado para "{q}"', nohistory: 'Nenhum modelo ainda', nohistoryHint: 'O que os agentes fizerem fica guardado aqui.',
    erase: 'Apagar do histórico', eraseSure: 'Apagar mesmo? Os arquivos .blend ficam.', eraseOpen: 'O Blender dele ainda está aberto', eraseFail: 'Não foi possível apagar',
    s_busy: 'Executando', s_photo: 'Tirando fotos', s_motion: 'Testando o movimento', s_think: 'Pensando', s_quiet: 'Parado há {n}', s_stuck: 'Travado', s_released: 'Entregue',
    s_expired: 'Sessão expirou', s_closed: 'Blender fechado', s_free: 'Livre',
    empty: 'Nenhum modelo em andamento', emptyHint: 'Quando um agente começar a modelar, o trabalho aparece aqui ao vivo.',
    nopreview: 'Sem prévia: o app estava fechado', loading: 'Carregando o modelo', nothing: 'Ainda não há nada na cena', away: 'O modelo está fora da vista. F ou Enquadrar volta a ele.', partialCard: 'Prévia parcial', tooBig: 'Modelo grande demais para a prévia', old: 'Este Blender abriu antes da atualização. O próximo já aparece ao vivo.',
    m0: 'Textura', m1: 'Sem textura', m2: 'Wireframe', m3: 'Renderizado', m4: 'Emissivo', unlit: 'Sem luz', through: 'Ver através', follow: 'Seguir', frame: 'Enquadrar', grid: 'Grade', gridT: 'Grade, eixos e bússola de vista (G)', numpad: 'teclado numérico', v_right: 'Vista da direita', v_left: 'Vista da esquerda', v_front: 'Vista de frente', v_behind: 'Vista de trás', v_top: 'Vista de cima', v_bottom: 'Vista de baixo',
    followT: 'A câmera acompanha o que o agente acabou de mudar', noemit: 'Nenhum material emissivo neste modelo', maybeemit: 'Nenhum brilho encontrado; alguns materiais são aproximados',
    approx: '{n} material aproximado na prévia', approxN: '{n} materiais aproximados na prévia', approxWhy: 'Só o Blender calcula: {why}. O modelo não mudou; a foto do Blender é a referência.',
    preview: 'Prévia ao vivo. A foto do Blender é a referência.', partial: 'Cena grande demais para a prévia inteira. Fora dela: {x}', liveError: 'A prévia não atualizou', liveErrorWhy: 'O modelo no Blender não foi afetado. Motivo: {x}', paused: 'Prévia pausada', pausedWhy: 'O agente deixou um objeto em modo de edição; ela volta quando ele sair.', nan: 'Coordenadas inválidas em {x}', more: 'e mais {n}: use a busca',
    parts: 'Peças', search: 'Buscar peça', hide: 'Ocultar', show: 'Mostrar', only: 'Isolar', all: 'Mostrar tudo', activity: 'Atividade', photo: 'Última foto do Blender', nophoto: 'O agente ainda não tirou fotos', gonephoto: 'A foto não está mais no disco',
    task: 'Tarefa', step: 'Agora', tris: 'triângulos', tris1: 'triângulo', objs: 'peças', objs1: 'peça', pose: 'pose {n}', ram: 'memória', time: 'tempo', ago: 'há {t}', day1: '1 dia', days: '{n} dias', agents: '{n} agentes', window: 'com janela', by: 'por {a}',
    c_exec: 'Modelou', c_turntable: 'Tirou fotos em volta', c_screenshot: 'Tirou uma foto', c_note: 'Mudou de tarefa', c_measure: 'Mediu encaixe', c_rig_test: 'Testou o movimento', c_scene: 'Conferiu medidas', c_save: 'Salvou', c_export_collection: 'Exportou', c_merge: 'Juntou arquivos',
    c_assets: 'Biblioteca de assets', c_view: 'Apontou uma parte', c_other: 'Trabalhou', added: 'novas: {n}', changed: 'alteradas: {n}', removed: 'removidas: {n}', failed: 'Falhou',
    keys: 'Botão direito gira|WASD voa|Q E desce e sobe|Shift devagar|Roda aproxima|F enquadra|G grade', forget: 'Tirar dos recentes', offline: 'O app perdeu a ligação com o hub. Se não voltar em instantes, feche esta janela e abra o Blender Hub de novo.', focus: 'O agente apontou para {x}', go: 'Ver', missing: 'Imagem não encontrada: {x}', lang: 'EN', close: 'Fechar',
  },
  en: {
    bench: 'Bench', running: 'In progress', recent: 'Recent', history: 'History', back: 'Bench',
    new: 'New', seeall: 'Mark as seen', livenow: 'Live', rev0: 'no reviews', rev1: '1 review', revs: '{n} reviews', notime: 'time not recorded', sinceT: '{t} since {d}', noname: 'No name', no3d: 'No 3D copy of this model',
    worktime: 'Creation time', worktimeWhy: 'Time agents worked on this model, every time added up. It stops when nobody does anything for 5 minutes.', reviews: 'Reviews', reviewsWhy: 'How many times the model was worked on again, or looked at by a reviewer, after it was delivered.', made: 'Created', lastwork: 'Last worked on',
    today: 'Today', yesterday: 'Yesterday', hsearch: 'Find a model or agent', mods: 'models', mods1: 'model', found: 'Found: {n}', nohit: 'Nothing found for "{q}"', nohistory: 'No models yet', nohistoryHint: 'What the agents make is kept here.',
    erase: 'Delete from history', eraseSure: 'Delete it? The .blend files stay.', eraseOpen: 'Its Blender is still open', eraseFail: 'It could not be deleted',
    s_busy: 'Running', s_photo: 'Taking photos', s_motion: 'Testing the motion', s_think: 'Thinking', s_quiet: 'Quiet for {n}', s_stuck: 'Stuck', s_released: 'Delivered',
    s_expired: 'Session expired', s_closed: 'Blender closed', s_free: 'Free',
    empty: 'No model in progress', emptyHint: 'When an agent starts modeling, the work appears here live.',
    nopreview: 'No preview: the app was closed', loading: 'Loading the model', nothing: 'Nothing in the scene yet', away: 'The model is out of view. F or Frame brings it back.', partialCard: 'Partial preview', tooBig: 'Model too large for the preview', old: 'This Blender was opened before the update. The next one shows up live.',
    m0: 'Texture', m1: 'No texture', m2: 'Wireframe', m3: 'Rendered', m4: 'Emissive', unlit: 'Unlit', through: 'See through', follow: 'Follow', frame: 'Frame', grid: 'Grid', gridT: 'Grid, axes and view gizmo (G)', numpad: 'numpad', v_right: 'Right view', v_left: 'Left view', v_front: 'Front view', v_behind: 'Back view', v_top: 'Top view', v_bottom: 'Bottom view',
    followT: 'The camera goes to what the agent just changed', noemit: 'No emissive material in this model', maybeemit: 'No glow found; some materials are approximate',
    approx: '{n} material approximated in the preview', approxN: '{n} materials approximated in the preview', approxWhy: 'Only Blender computes: {why}. The model is unchanged; the Blender photo is the reference.',
    preview: 'Live preview. The Blender photo is the reference.', partial: 'Scene too large for the full preview. Left out: {x}', liveError: 'The preview could not be updated', liveErrorWhy: 'The model in Blender is not affected. Reason: {x}', paused: 'Preview paused', pausedWhy: 'The agent left an object in Edit Mode; it resumes when that ends.', nan: 'Invalid coordinates in {x}', more: 'and {n} more: use the search',
    parts: 'Parts', search: 'Find a part', hide: 'Hide', show: 'Show', only: 'Isolate', all: 'Show all', activity: 'Activity', photo: 'Latest Blender photo', nophoto: 'The agent has not taken photos yet', gonephoto: 'The photo is no longer on disk',
    task: 'Task', step: 'Now', tris: 'triangles', tris1: 'triangle', objs: 'parts', objs1: 'part', pose: 'pose {n}', ram: 'memory', time: 'time', ago: '{t} ago', day1: '1 day', days: '{n} days', agents: '{n} agents', window: 'windowed', by: 'by {a}',
    c_exec: 'Modeled', c_turntable: 'Took photos all around', c_screenshot: 'Took a photo', c_note: 'Changed task', c_measure: 'Measured a fit', c_rig_test: 'Tested the motion', c_scene: 'Checked sizes', c_save: 'Saved', c_export_collection: 'Exported', c_merge: 'Merged files',
    c_assets: 'Asset library', c_view: 'Pointed at a part', c_other: 'Worked', added: 'new: {n}', changed: 'changed: {n}', removed: 'removed: {n}', failed: 'Failed',
    keys: 'Right button turns|WASD flies|Q E down and up|Shift slow|Wheel zooms|F frames|G grid', forget: 'Remove from recent', offline: 'The app lost its connection to the hub. If it does not come back shortly, close this window and open Blender Hub again.', focus: 'The agent pointed at {x}', go: 'View', missing: 'Image not found: {x}', lang: 'PT', close: 'Close',
  },
};
let lang = localStorage.getItem('lang') || ((navigator.language || 'en').toLowerCase().startsWith('pt') ? 'pt' : 'en');
export const t = (k, v = {}) => (T[lang][k] ?? k).replace(/\{(\w+)\}/g, (_, n) => v[n] ?? '');
export const getLang = () => lang;
export const setLang = l => { lang = l; localStorage.setItem('lang', l); document.documentElement.lang = l === 'pt' ? 'pt-BR' : 'en'; };
export const num = n => (n ?? 0).toLocaleString(lang === 'pt' ? 'pt-BR' : 'en-US');
const formats = new Map(); // making one is slow, and a long history writes hundreds of dates every second
const fmt = (s, o) => { const k = lang + JSON.stringify(o); if (!formats.has(k)) formats.set(k, new Intl.DateTimeFormat(lang === 'pt' ? 'pt-BR' : 'en-US', o)); return formats.get(k).format(new Date(s * 1000)); };
export const day = s => fmt(s, { day: '2-digit', month: '2-digit' });
export const moment = s => fmt(s, { day: '2-digit', month: '2-digit', year: 'numeric', hour: '2-digit', minute: '2-digit' });
export const monthOf = s => { const x = fmt(s, { month: 'long', year: 'numeric' }); return x[0].toUpperCase() + x.slice(1); };
export const clock = s => { s = Math.max(0, Math.floor(s)); const p = n => String(n).padStart(2, '0'); return s < 3600 ? `${Math.floor(s / 60)}:${p(s % 60)}` : `${Math.floor(s / 3600)}:${p(Math.floor(s % 3600 / 60))}:${p(s % 60)}`; };
export const dur = s => { s = Math.max(0, Math.floor(s)); return s < 60 ? `${s}s` : s < 3600 ? `${Math.floor(s / 60)} min` : `${Math.floor(s / 3600)}h${String(Math.floor(s % 3600 / 60)).padStart(2, '0')}`; };
// how long ago: hours up to a day, then days; after a week the date says more
export const age = s => s < 3600 ? dur(s) : s < 86400 ? `${Math.floor(s / 3600)} h` : s < 172800 ? t('day1') : t('days', { n: Math.floor(s / 86400) });
export const ago = (at, now) => now - at < 604800 ? t('ago', { t: age(Math.max(0, now - at)) }) : fmt(at, { day: '2-digit', month: '2-digit', year: 'numeric' });
