/**
 * The Stories page's body: the editors' note, then one story per customer beside its
 * picture. Each story keeps its own anchor (`/storyboard#field-note-anna`), and the
 * whole page sits on the storefront's column, so it shares the nav's left edge.
 * Copy lives in `copy.ts` (`STORIES_PAGE`, `STORIES`).
 */
import { STORIES, STORIES_PAGE, type Story } from '../copy'
import ResponsiveImage from './ResponsiveImage'
import '../styles/stories.css'

export default function FieldNotes() {
  return (
    <section
      data-testid="field-notes"
      aria-labelledby="stories-heading"
      className="pellier-edit-shell stories"
    >
      <h1 id="stories-heading" className="pellier-statement stories-title">{STORIES_PAGE.TITLE}</h1>
      <p className="stories-lead">{STORIES_PAGE.LEAD}</p>
      {STORIES.map((story, index) => <StoryRow key={story.id} story={story} index={index} />)}
    </section>
  )
}

function StoryRow({ story, index }: { story: Story; index: number }) {
  const headingId = `${story.id}-heading`
  return (
    <article
      id={story.id}
      tabIndex={-1}
      aria-labelledby={headingId}
      data-testid={`field-note-${index}`}
      className="story"
    >
      <div className="story-photo">
        <ResponsiveImage
          src={story.imageUrl}
          alt={story.imageAlt}
          loading={index === 0 ? 'eager' : 'lazy'}
          sizes="(min-width: 760px) 420px, 92vw"
          pictureClassName="block h-full w-full"
          className="h-full w-full object-cover"
        />
      </div>
      <div>
        <p className="story-who">{story.who}</p>
        <h2 id={headingId} className="story-title">{story.title}</h2>
        <p className="story-body">{story.body}</p>
      </div>
    </article>
  )
}
