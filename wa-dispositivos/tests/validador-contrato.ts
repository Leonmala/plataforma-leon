// Validador de schema do contrato de ingest (specs fase-2-3, seção 1), escrito à mão para os testes.
// Devolve a lista de problemas; vazia = evento válido.

const TIPOS_MSG = [
  "texto",
  "imagem",
  "audio",
  "video",
  "documento",
  "figurinha",
  "contato",
  "localizacao",
  "enquete",
  "outro",
];
const ORIGENS = ["tempo_real", "historico"];

type Obj = Record<string, unknown>;

function ehObj(v: unknown): v is Obj {
  return typeof v === "object" && v !== null && !Array.isArray(v);
}

function strOuNull(o: Obj, campo: string, erros: string[], prefixo = ""): void {
  const v = o[campo];
  if (v !== null && typeof v !== "string") erros.push(`${prefixo}${campo}: string|null esperado`);
}

function strObrig(o: Obj, campo: string, erros: string[]): void {
  const v = o[campo];
  if (typeof v !== "string" || v === "") erros.push(`${campo}: string não vazia esperada`);
}

function chaves(o: Obj, permitidas: string[], erros: string[], prefixo = ""): void {
  for (const k of Object.keys(o)) {
    if (!permitidas.includes(k)) erros.push(`${prefixo}${k}: campo fora do contrato`);
  }
  for (const k of permitidas) {
    if (!(k in o)) erros.push(`${prefixo}${k}: campo ausente`);
  }
}

function jidCanonico(v: unknown): boolean {
  return typeof v === "string" && /^[0-9A-Za-z._-]+@(s\.whatsapp\.net|lid|g\.us)$/.test(v);
}

function validarPessoaRef(o: Obj, erros: string[], prefixo: string, comNome: boolean): void {
  for (const c of ["jid", "numero", "lid"]) strOuNull(o, c, erros, prefixo);
  if (comNome) strOuNull(o, "nome", erros, prefixo);
  if (typeof o["jid"] === "string" && !jidCanonico(o["jid"])) erros.push(`${prefixo}jid: não canônico`);
  if (typeof o["lid"] === "string" && !/^[0-9A-Za-z._-]+@lid$/.test(o["lid"])) {
    erros.push(`${prefixo}lid: não canônico`);
  }
  if (typeof o["numero"] === "string" && !/^\d+$/.test(o["numero"])) erros.push(`${prefixo}numero: só dígitos`);
}

export function validarEvento(ev: unknown): string[] {
  const erros: string[] = [];
  if (!ehObj(ev)) return ["evento não é objeto"];
  const tipo = ev["tipo"];
  switch (tipo) {
    case "chat":
      chaves(ev, ["tipo", "chat_jid", "nome", "grupo"], erros);
      if (!jidCanonico(ev["chat_jid"])) erros.push("chat_jid: não canônico");
      strOuNull(ev, "nome", erros);
      if (typeof ev["grupo"] !== "boolean") erros.push("grupo: boolean esperado");
      break;
    case "membros": {
      chaves(ev, ["tipo", "chat_jid", "membros"], erros);
      if (!jidCanonico(ev["chat_jid"])) erros.push("chat_jid: não canônico");
      const membros = ev["membros"];
      if (!Array.isArray(membros)) {
        erros.push("membros: array esperado");
        break;
      }
      membros.forEach((m: unknown, i: number) => {
        if (!ehObj(m)) {
          erros.push(`membros[${i}]: objeto esperado`);
          return;
        }
        chaves(m, ["jid", "numero", "lid", "admin"], erros, `membros[${i}].`);
        validarPessoaRef(m, erros, `membros[${i}].`, false);
        if (typeof m["admin"] !== "boolean") erros.push(`membros[${i}].admin: boolean esperado`);
      });
      break;
    }
    case "pessoa":
      chaves(ev, ["tipo", "numero", "lid", "nome"], erros);
      validarPessoaRef({ jid: null, ...ev }, erros, "", true);
      if (ev["numero"] === null && ev["lid"] === null) erros.push("pessoa sem numero nem lid");
      break;
    case "mensagem": {
      chaves(
        ev,
        ["tipo", "msg_id", "chat_jid", "de_mim", "ts", "remetente", "tipo_msg", "texto", "citada_id", "origem"],
        erros,
      );
      strObrig(ev, "msg_id", erros);
      if (!jidCanonico(ev["chat_jid"])) erros.push("chat_jid: não canônico");
      if (typeof ev["de_mim"] !== "boolean") erros.push("de_mim: boolean esperado");
      if (!Number.isInteger(ev["ts"]) || (ev["ts"] as number) <= 0) erros.push("ts: inteiro positivo (segundos)");
      if ((ev["ts"] as number) > 99_999_999_999) erros.push("ts: parece milissegundos");
      const rem = ev["remetente"];
      if (!ehObj(rem)) erros.push("remetente: objeto esperado");
      else {
        chaves(rem, ["jid", "numero", "lid", "nome"], erros, "remetente.");
        validarPessoaRef(rem, erros, "remetente.", true);
      }
      if (!TIPOS_MSG.includes(String(ev["tipo_msg"]))) erros.push("tipo_msg: fora do enum");
      strOuNull(ev, "texto", erros);
      strOuNull(ev, "citada_id", erros);
      if (!ORIGENS.includes(String(ev["origem"]))) erros.push("origem: fora do enum");
      break;
    }
    case "edicao":
      chaves(ev, ["tipo", "msg_id", "chat_jid", "texto", "ts"], erros);
      strObrig(ev, "msg_id", erros);
      if (!jidCanonico(ev["chat_jid"])) erros.push("chat_jid: não canônico");
      strOuNull(ev, "texto", erros);
      if (!Number.isInteger(ev["ts"]) || (ev["ts"] as number) <= 0) erros.push("ts: inteiro positivo (segundos)");
      break;
    case "apagada":
      chaves(ev, ["tipo", "msg_id", "chat_jid"], erros);
      strObrig(ev, "msg_id", erros);
      if (!jidCanonico(ev["chat_jid"])) erros.push("chat_jid: não canônico");
      break;
    default:
      erros.push(`tipo desconhecido: ${String(tipo)}`);
  }
  return erros;
}

export function validarLote(corpo: unknown): string[] {
  if (!ehObj(corpo) || !Array.isArray(corpo["eventos"])) return ["corpo: {eventos: []} esperado"];
  const eventos = corpo["eventos"] as unknown[];
  const erros: string[] = [];
  if (eventos.length > 500) erros.push("mais de 500 eventos");
  if (Buffer.byteLength(JSON.stringify(corpo)) > 4 * 1024 * 1024) erros.push("corpo acima de 4 MB");
  eventos.forEach((e, i) => {
    for (const p of validarEvento(e)) erros.push(`eventos[${i}]: ${p}`);
  });
  return erros;
}
