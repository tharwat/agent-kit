// Copyright 2026 Tharwat Abdul-Malik. Part of agent-kit (MIT License).
// The redesign panel for an unattended run (.claude/ticket-trains/run-rules.md). When a /post-op round returns
// next = redesign and the owner is away, this decides instead of the redesign note to the owner: three panelists
// with no author context each judge, separately, whether the part needs a redesign and what it is; a fourth agent
// compares their proposals. Code, not an agent, then applies the rule: approved only when all three say a redesign
// is needed, propose the same kind of change, and none of them finds it touches the ticket's scope, an owner
// decision or an Owner-Kept Gate. Anything else returns `approved: false` with the three views for the owner.
// Run it by scriptPath (<repo root>/.claude/workflows/redesign-panel.js), never by name.
export const meta = {
  name: 'redesign-panel',
  description: 'Unattended redesign decision: 3 independent panelists propose, a comparer checks they agree, code decides',
  whenToUse: 'Called under the unattended run rules when a /post-op round returns next = redesign (args: ticket, repo, base, part, findings, sharedCauses, contract, decisions, plan, earlier)',
  phases: [
    { title: 'Judge', detail: '3 panelists, no author context, each proposes on its own' },
    { title: 'Compare', detail: 'one agent checks whether the three proposals are the same change' },
  ],
}

const A = args || {}
const text = x => (typeof x === 'string' && x.trim()) || null
const list = x => (Array.isArray(x) ? x.map(String).filter(s => s.trim()) : [])
const PART = list(A.part)
const FINDINGS = list(A.findings)
const CHOICES = ['remove', 'reuse', 'closed shape']

const refuse = why => {
  log(why)
  return { ticket: A.ticket || null, ran: false, approved: false, reason: why, choice: null, change: null, views: [], comparison: null }
}
if (!PART.length || !FINDINGS.length) return refuse('args.part and args.findings are required (from the round\'s next.part and next.findings)')
if (!text(A.base)) return refuse('args.base is missing (origin/<MAIN_BRANCH>)')

const BRIEF = [
  `Ticket: ${A.ticket || '(none)'}.`,
  text(A.repo) ? `Work only in the project at ${A.repo}: run every command there (cd ${A.repo} first).` : '',
  `The branch's change is the merge-base diff against ${A.base}, working tree included: \`git diff $(git merge-base ${A.base} HEAD)\`.`,
  `The part where patching has stopped working: ${PART.join(', ')}.`,
  'The review findings that stopped the patching there (each says why):',
  ...FINDINGS.map(f => `- ${f}`),
  ...(list(A.sharedCauses).length ? ['Shared causes two verifiers confirmed:', ...list(A.sharedCauses).map(c => `- ${c}`)] : []),
  `The ticket's acceptance contract (what must stay true): ${A.contract || '(not given)'}`,
  `The owner's decisions on the ticket (binding): ${A.decisions || '(not given)'}`,
  `The plan: ${A.plan || '(not given)'}`,
  ...(list(A.earlier).length ? ['Redesigns already made on this ticket (do not propose the same again):', ...list(A.earlier).map(e => `- ${e}`)] : []),
].filter(Boolean).join('\n')

const VIEW = {
  type: 'object',
  properties: {
    needed: { type: 'boolean' },
    choice: { type: 'string', enum: [...CHOICES, 'none'] },
    change: { type: 'string' },
    deletes: { type: 'string' },
    keeps_contract: { type: 'boolean' },
    touches_decision: { type: 'boolean' },
    changes_scope: { type: 'boolean' },
    gate: { type: 'boolean' },
    pro: { type: 'string' },
    con: { type: 'string' },
    evidence: { type: 'string' },
  },
  required: ['needed', 'choice', 'change', 'deletes', 'keeps_contract', 'touches_decision', 'changes_scope', 'gate', 'pro', 'con', 'evidence'],
}

const ASK = [
  'You are one of three independent panelists. You have no context from the author of this code, and you do not see the other panelists. Read the code, the findings, the contract and the decisions yourself.',
  'Decide whether this part needs a redesign rather than more patches, and if so, what. Take the first choice that works:',
  '- "remove": remove the protection or the part. Say what is lost, how rare the case is and what one occurrence costs. Accepting a small, rare loss is a valid design.',
  '- "reuse": reuse a state or mechanism that already exists, with its file:line.',
  '- "closed shape": a stored state with its allowed moves and one writer, a rule on structure or position, or a model call with a fixed output that fails closed. Never another pattern, word list, exception or state worked out from several fields.',
  'Set needed to false (choice "none") when patching the findings one by one is the better fix; say why in evidence.',
  'change: the redesign in two or three sentences, concrete enough to build. deletes: the code it removes (file:line ranges).',
  'keeps_contract: true only when every contract row still holds after the change.',
  'touches_decision: true when the change goes against, or needs, an owner decision the ticket does not already settle.',
  'changes_scope: true when it changes what the ticket delivers to users. gate: true when it needs a migration, a deploy, a new secret or permission, or any action an owner must take.',
  'pro and con: one line each, for the owner if the panel does not agree. evidence: file:line.',
  'Do not modify any file.',
].join('\n')

const views = (await parallel(['a', 'b', 'c'].map(n => () =>
  agent(`${ASK}\n\n${BRIEF}`, { label: `panel:${n}`, phase: 'Judge', schema: VIEW })))).map(v => v || null)

const returned = views.filter(Boolean)
const why = []
if (returned.length < 3) why.push(`${3 - returned.length} panelist(s) returned nothing`)
if (returned.some(v => !v.needed)) why.push('not every panelist says a redesign is needed')
if (returned.some(v => !CHOICES.includes(v.choice))) why.push('a panelist named no redesign choice')
if (new Set(returned.map(v => v.choice)).size > 1) why.push(`the panelists chose different kinds of change (${returned.map(v => v.choice).join(', ')})`)
if (returned.some(v => !v.keeps_contract)) why.push('a panelist finds a contract row would no longer hold')
if (returned.some(v => v.touches_decision)) why.push('a panelist finds it touches an owner decision')
if (returned.some(v => v.changes_scope)) why.push('a panelist finds it changes what the ticket delivers')
if (returned.some(v => v.gate)) why.push('a panelist finds it needs an owner action (an Owner-Kept Gate)')

// Only when the votes already agree on everything above is the comparer asked whether the three are one change.
const COMPARE = {
  type: 'object',
  properties: { same: { type: 'boolean' }, change: { type: 'string' }, why: { type: 'string' } },
  required: ['same', 'change', 'why'],
}
const comparison = why.length ? null : await agent(
  'Three panelists each proposed a redesign for the same part of a code change. Decide whether they propose the SAME change: the same core approach, touching the same code, so that building one builds them all. Differences in wording or detail are fine; a different mechanism, a different state, or a different place in the code is not. If they are the same, write the one change to build, in two or three sentences, keeping what all three agree on and nothing only one proposes. Do not modify any file.\n\n' +
  returned.map((v, i) => `Panelist ${i + 1} (${v.choice}): ${v.change}\nDeletes: ${v.deletes}\nEvidence: ${v.evidence}`).join('\n\n') +
  `\n\n${BRIEF}`,
  { label: 'compare', phase: 'Compare', schema: COMPARE })
if (!why.length && !comparison) why.push('the comparison returned nothing')
if (comparison && !comparison.same) why.push(`the proposals are not the same change: ${comparison.why}`)

const approved = why.length === 0
log(approved ? `approved: ${returned[0].choice}` : `not approved: ${why.join('; ')}`)
return {
  ticket: A.ticket || null,
  ran: true,
  approved,
  reason: approved ? 'all three panelists agree, and nothing touches the contract, scope, an owner decision or a gate' : why.join('; '),
  choice: approved ? returned[0].choice : null,
  change: approved ? comparison.change : null,
  part: PART,
  views: views.map((v, i) => v && { panelist: i + 1, ...v }),
  comparison,
}
