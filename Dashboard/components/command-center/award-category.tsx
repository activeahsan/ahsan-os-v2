'use client';

const rules={
 completion:'An explicitly completed activity: 10 XP, capped at 60 per reporting day.',
 outcome:'A distinct achieved result with supporting evidence: 5 XP, capped at 25. Do not log the same result repeatedly.',
 capacity:'Deliberately completed exercise or recovery: 2 XP, capped at 10. Select Health and enter positive workout or recovery minutes; passive readings do not qualify.',
 review:'A completed reflection or review: 1 XP, capped at 5. A plan to reflect is not a completed review.',
};

export function AwardCategory({value,onChange}:{value:string;onChange:(value:string)=>void}){
 const selected=value in rules?value as keyof typeof rules:'completion';
 return <label>Credit category<select value={selected} onChange={e=>onChange(e.target.value)}>
  {Object.keys(rules).map(category=><option key={category} value={category}>{category[0].toUpperCase()+category.slice(1)}</option>)}
 </select><small>{rules[selected]} Your clear completion statement may be self-reported evidence. Credit is per record, not multiplied by units.</small></label>;
}
