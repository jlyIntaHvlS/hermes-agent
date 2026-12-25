/**
 * The board lays out one full-width ROW per status: every card of a status
 * shares that status's colour (COLUMN_META tone) and sits on the same row,
 * side by side — instead of being stacked down a narrow column. These run the
 * REAL board page with only the REST layer mocked, and pin the row contract
 * plus the behaviours that ride it (drag-to-move, collapse, search filter).
 */
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

// Test harness supplies the host's locale registration, as plugin loading does.
import { registerPluginLocales } from '@/i18n/plugin-i18n'

import type * as KanbanApi from './api'
import { $boardSlug, $collapsedLanes } from './api'
import { KanbanBoardPage } from './board'
import { KANBAN_LOCALES } from './i18n'
import { COLUMN_META } from './types'

const { patchTask } = vi.hoisted(() => ({
  patchTask: vi.fn(async (_id: string, _patch: Record<string, unknown>): Promise<{ task: null }> => ({ task: null }))
}))

vi.mock('./api', async importOriginal => ({
  ...(await importOriginal<typeof KanbanApi>()),
  fetchBoards: vi.fn(async () => ({
    boards: [{ name: 'Main', project_id: null, slug: 'main', total: 8 }],
    current: 'main'
  })),
  fetchBoard: vi.fn(async () => ({
    assignees: ['alpha'],
    columns: [
      { name: 'triage', tasks: [{ id: 't_tr0', status: 'triage', title: 'Triage it' }] },
      { name: 'todo', tasks: [{ id: 't_td1', status: 'todo', title: 'Todo one' }] },
      { name: 'scheduled', tasks: [{ id: 't_sc1', status: 'scheduled', title: 'Scheduled one' }] },
      {
        name: 'ready',
        tasks: [
          { id: 't_rd1', status: 'ready', title: 'Ready one' },
          { id: 't_rd2', status: 'ready', title: 'Ready two' },
          { id: 't_rd3', status: 'ready', title: 'Ready three' }
        ]
      },
      { name: 'running', tasks: [{ id: 't_rn1', status: 'running', title: 'Running one' }] },
      {
        name: 'blocked',
        tasks: [
          { id: 't_bk1', status: 'blocked', title: 'Blocked one' },
          { id: 't_bk2', status: 'blocked', title: 'Blocked two' }
        ]
      },
      { name: 'review', tasks: [{ id: 't_rv1', status: 'review', title: 'Review one' }] },
      { name: 'done', tasks: [{ id: 't_dn1', status: 'done', title: 'Done one' }] }
    ],
    latest_event_id: 0,
    now: 0,
    tenants: []
  })),
  fetchOrchestration: vi.fn(async () => ({ default_assignee: '' })),
  fetchProfiles: vi.fn(async () => ({ profiles: [] })),
  patchTask
}))

let disposeLocales: () => void = () => undefined

beforeEach(() => {
  disposeLocales = registerPluginLocales('kanban', KANBAN_LOCALES)
  $collapsedLanes.set({})
})

afterEach(() => {
  cleanup()
  disposeLocales()
  $boardSlug.set('')
  $collapsedLanes.set({})
  patchTask.mockClear()
})

const renderBoard = () => {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })

  return render(
    <QueryClientProvider client={client}>
      <KanbanBoardPage />
    </QueryClientProvider>
  )
}

/** What the browser reports for an inline colour (`#60a5fa` → `rgb(96, 165, 250)`). */
const normalized = (color: string) => {
  const probe = document.createElement('div')
  probe.style.color = color

  return probe.style.color
}

const lanes = (container: HTMLElement) => [...container.querySelectorAll<HTMLElement>('[data-kanban-lane]')]
const lane = (container: HTMLElement, status: string) =>
  container.querySelector<HTMLElement>(`[data-kanban-lane="${status}"]`)!
const strip = (container: HTMLElement, status: string) =>
  container.querySelector<HTMLElement>(`[data-kanban-lane-cards="${status}"]`)!
const cells = (scope: HTMLElement) => [...scope.querySelectorAll<HTMLElement>('[data-kanban-card-cell]')]

describe('kanban board: status rows', () => {
  it('lays the board out as stacked rows, one per status, in board order', async () => {
    const { container } = renderBoard()
    await screen.findByText('Ready one')

    const board = container.querySelector<HTMLElement>('[data-kanban-lanes="rows"]')!
    expect(board).not.toBeNull()
    // Rows stack vertically on the board; each row's cards run left → right.
    expect(board.className).toContain('flex-col')
    expect(board.className).toContain('overflow-y-auto')
    expect(board.className).not.toContain('overflow-x-auto')

    expect(lanes(container).map(el => el.dataset.kanbanLane)).toEqual([
      'triage',
      'todo',
      'scheduled',
      'ready',
      'running',
      'blocked',
      'review',
      'done'
    ])

    for (const el of lanes(container)) {
      const status = el.dataset.kanbanLane!
      // Every row is a full-width band, not a narrow fixed-width column.
      expect(el.className).toContain('w-full')
      expect(el.className).not.toContain('w-64')
      expect(el.className).not.toContain('h-full')
      expect(el.dataset.kanbanTone).toBe(COLUMN_META[status].tone)
    }
  })

  it('puts every card of one status on that status row, side by side, and nothing else', async () => {
    const { container } = renderBoard()
    await screen.findByText('Ready one')

    for (const status of ['triage', 'todo', 'scheduled', 'ready', 'running', 'blocked', 'review', 'done']) {
      const rowStrip = strip(container, status)
      const rowCells = cells(rowStrip)

      expect(rowStrip.className).toContain('flex-row')
      expect(rowStrip.className).not.toContain('flex-col')
      // One row, one colour: every card on the row belongs to the row's status...
      expect(rowCells.length).toBeGreaterThan(0)
      expect(new Set(rowCells.map(cell => cell.dataset.kanbanCardCell))).toEqual(new Set([status]))
      // ...and the card's own left border carries that status's tone.
      for (const cell of rowCells) {
        const card = cell.firstElementChild as HTMLElement
        expect(card.style.borderLeftColor).toBe(normalized(COLUMN_META[status].tone))
        expect(card.className).toContain('h-full')
      }
      // ...and no card of this status leaks out onto another row.
      const board = container.querySelector<HTMLElement>('[data-kanban-lanes="rows"]')!
      expect(board.querySelectorAll(`[data-kanban-card-cell="${status}"]`)).toHaveLength(rowCells.length)
    }

    const readyText = cells(strip(container, 'ready')).map(cell => cell.textContent ?? '')
    expect(readyText).toHaveLength(3)
    for (const title of ['Ready one', 'Ready two', 'Ready three']) {
      expect(readyText.some(text => text.includes(title))).toBe(true)
    }
    expect(cells(strip(container, 'blocked'))).toHaveLength(2)

    const totalCells = lanes(container).reduce((sum, row) => {
      const rowStrip = strip(container, row.dataset.kanbanLane!)

      return sum + cells(rowStrip).length
    }, 0)
    expect(totalCells).toBe(11)
  })

  it('still moves a card to another status by dropping it on that status row', async () => {
    const { container } = renderBoard()
    await screen.findByText('Ready one')

    const card = screen.getByText('Ready one').closest<HTMLElement>('[draggable="true"]')!
    const dataTransfer = {
      dropEffect: '',
      effectAllowed: '',
      getData: () => 't_rd1',
      setData: () => undefined,
      setDragImage: () => undefined
    }

    fireEvent.dragStart(card, { dataTransfer })
    fireEvent.dragOver(lane(container, 'blocked'), { dataTransfer })
    fireEvent.drop(lane(container, 'blocked'), { dataTransfer })

    await waitFor(() => expect(patchTask).toHaveBeenCalledWith('t_rd1', { status: 'blocked' }))
  })

  it('collapses a row to a slim bar (still a drop target) and expands it again', async () => {
    const { container } = renderBoard()
    await screen.findByText('Ready one')

    fireEvent.click(screen.getByRole('button', { name: 'Collapse Ready' }))

    const bar = lane(container, 'ready')
    expect(bar.dataset.collapsed).toBe('true')
    expect(bar.tagName).toBe('BUTTON')
    expect(bar.className).toContain('w-full')
    expect(bar.textContent).toContain('Ready')
    expect(bar.textContent).toContain('3')
    expect(strip(container, 'ready')).toBeNull()
    // The other rows keep their cards.
    expect(screen.getByText('Blocked one')).toBeTruthy()

    const dataTransfer = {
      dropEffect: '',
      effectAllowed: '',
      getData: () => 't_td1',
      setData: () => undefined,
      setDragImage: () => undefined
    }

    fireEvent.dragOver(bar, { dataTransfer })
    fireEvent.drop(bar, { dataTransfer })
    await waitFor(() => expect(patchTask).toHaveBeenCalledWith('t_td1', { status: 'ready' }))

    fireEvent.click(screen.getByRole('button', { name: 'Expand Ready' }))
    expect(lane(container, 'ready').dataset.collapsed).toBeUndefined()
    expect(cells(strip(container, 'ready'))).toHaveLength(3)
  })

  it('keeps the search filter working inside the rows', async () => {
    const { container } = renderBoard()
    await screen.findByText('Ready one')

    fireEvent.change(screen.getByLabelText('Filter cards…'), { target: { value: 'Blocked one' } })

    await waitFor(() => expect(screen.queryByText('Ready one')).toBeNull())
    expect(screen.getByText('Blocked one')).toBeTruthy()
    expect(screen.queryByText('Blocked two')).toBeNull()
    // The surviving card still sits on its own status row.
    const survivors = cells(strip(container, 'blocked'))
    expect(survivors).toHaveLength(1)
    expect(survivors[0].dataset.kanbanCardCell).toBe('blocked')
    expect(screen.getByText('Blocked one').closest('[data-kanban-card-cell]')).toBe(survivors[0])
    // Rows the filter drained auto-collapse to their bar — no card left on them.
    expect(container.querySelectorAll('[data-kanban-card-cell="ready"]')).toHaveLength(0)
    expect(lane(container, 'ready').dataset.collapsed).toBe('true')
  })
})
