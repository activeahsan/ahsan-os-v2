import type {Revision} from '@/lib/contracts';

export function ReviewBody({revision}:{revision:Revision}){
 const review=revision.coaching_review;
 if(!review)return revision.narrative?<section className="cc-narrative" aria-label="Your review">{revision.narrative.text.split('\n\n').map((text,i)=><p key={i}>{text}</p>)}</section>:<p>Your review is not available yet.</p>;
 return <section className="cc-narrative cc-coaching-review" aria-label="Your review">
  <p className="cc-review-intro">{review.intro}</p>
  {review.sections.map((section,i)=><section key={i} className="cc-review-section"><h3>{section.heading}</h3>{section.paragraphs.map((text,j)=><p key={j}>{text}</p>)}{section.items.length>0&&(section.heading==='Try next'?<ol>{section.items.map((text,j)=><li key={j}>{text}</li>)}</ol>:<ul>{section.items.map((text,j)=><li key={j}>{text}</li>)}</ul>)}</section>)}
  {revision.narrative&&<details className="cc-original-review"><summary>Original published review</summary><p className="cc-meta">The concise view uses this revision’s saved data. Its original text and numbers are unchanged.</p>{revision.narrative.text.split('\n\n').map((text,i)=><p key={i}>{text}</p>)}</details>}
 </section>;
}
