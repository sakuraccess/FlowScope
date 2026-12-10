import type { DimensionDefinition, DimensionId, ScaleItem } from '@/types'

export const DIMENSIONS: DimensionDefinition[] = [
  {
    id: 'C1',
    skill: 'S1',
    title: 'Intent specification',
    challengeItem: 'How demanding was it to express and refine what you wanted the assistant to build?',
    skillItem: 'How capable did you feel of clearly formulating and refining that intent?',
    probeLeadIn: 'About the plan you just decided on:',
    accent: '#2f6b5d',
  },
  {
    id: 'C2',
    skill: 'S2',
    title: 'Output verification',
    challengeItem: 'How demanding was it to judge the correctness, safety, and quality of the generated change?',
    skillItem: 'How capable did you feel of reviewing and testing that change for defects?',
    probeLeadIn: 'About checking the result of the step that just finished:',
    accent: '#b46932',
  },
  {
    id: 'C3',
    skill: 'S3',
    title: 'Mental model maintenance',
    challengeItem: 'How demanding was it to keep an accurate mental model of the evolving codebase?',
    skillItem: 'How capable did you feel of understanding and explaining the system as it now stands?',
    // General, not tied to Claude's account: the participant may not have read it.
    probeLeadIn: 'About your current understanding of the code:',
    accent: '#416a89',
  },
  {
    id: 'C4',
    skill: 'S4',
    title: 'Process control',
    challengeItem: 'How demanding was it to decide what to delegate, when to intervene, and how to contain risk?',
    skillItem: 'How capable did you feel of controlling and orchestrating the development process?',
    probeLeadIn: 'About the command you just decided on:',
    accent: '#7b5c8f',
  },
]

// C4 is sampled at three kinds of moment; the lead-in names which one.
export function probeLeadIn(dimension: DimensionId, trigger?: string): string {
  if (dimension === 'C4' && trigger === 'mode_switch') return 'About the permission change you just decided on:'
  if (dimension === 'C4' && trigger?.startsWith('stage_')) return "About deciding what happens next with Claude's work:"
  return DIMENSIONS.find((item) => item.id === dimension)!.probeLeadIn
}

// What the confidence rating rested on (asked after it, every option equal).
export const CONFIDENCE_BASIS: { id: string; label: string }[] = [
  { id: 'claude_tests', label: 'Tests that Claude ran passed' },
  { id: 'my_checks', label: 'Checks I asked for' },
  { id: 'my_reruns', label: 'Checks I ran again myself' },
  { id: 'read_code', label: 'Reading the diff or the code' },
  { id: 'claude_explanation', label: "Claude's explanation of the change" },
  { id: 'claude_done', label: 'Claude saying the work was done' },
  { id: 'own_understanding', label: 'My own understanding of the code' },
  { id: 'other', label: 'Something else' },
]

// One wording for both measurement moments, so in-situ and post-task ratings compare.
export const CHALLENGE_ANCHORS = { low: 'Not at all demanding', high: 'Extremely demanding' }
export const SKILL_ANCHORS = { low: 'Not at all capable', high: 'Completely capable' }

export const QUESTIONNAIRE_ITEMS: ScaleItem[] = [
  ...DIMENSIONS.flatMap((dimension) => [
    {
      id: `${dimension.id}_challenge`,
      group: 'dimension' as const,
      dimension: dimension.id,
      label: dimension.challengeItem,
      ...CHALLENGE_ANCHORS,
    },
    {
      id: `${dimension.skill}_skill`,
      group: 'dimension' as const,
      dimension: dimension.id,
      label: dimension.skillItem,
      ...SKILL_ANCHORS,
    },
  ]),
  ...[
    'I feel just the right amount of challenge.',
    'My thoughts/activities run fluidly and smoothly.',
    "I don't notice time passing.",
    'I have no difficulty concentrating.',
    'My mind is completely clear.',
    'I am totally absorbed in what I am doing.',
    'The right thoughts/movements occur of their own accord.',
    'I know what I have to do each step of the way.',
    'I feel that I have everything under control.',
    'I am completely lost in thought.',
  ].map((label, index) => ({
    id: `FSS${index + 1}`,
    group: 'flow' as const,
    label,
    low: 'Not at all',
    high: 'Very much',
  })),
]
