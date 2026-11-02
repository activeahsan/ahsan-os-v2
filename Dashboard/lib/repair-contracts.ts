import {z} from 'zod';
import {metricSchema} from './contracts';
const clock=z.string().regex(/^(?:[01]\d|2[0-3]):[0-5]\d$/);
export const routinePreferences=z.object({version:z.literal(1),active_pillars:z.array(z.enum(['business','work','health','learning','ca_studies'])).max(5),morning:clock,evening:clock,quiet_start:clock,quiet_end:clock,sleep_start:clock,sleep_end:clock,private_telegram_recall:z.boolean()}).strict();
export const routineSchema=z.object({preferences:routinePreferences,revision:z.number().int().min(1)});
export const healthStatusSchema=z.object({operational_date:z.string(),timezone:z.string(),last_sync:z.string().nullable(),capabilities:z.array(z.object({metric:z.string(),status:z.enum(['received','not_observed','not_exported','needs_investigation']),detail:z.string()})).max(50),latest_observations:z.record(metricSchema.nullable()),backfill_start:z.string(),backfill_instruction:z.string()});
export const xpPreviewSchema=z.object({preview_id:z.string().uuid(),input_hash:z.string(),expires_at:z.string(),scoring_version:z.string(),historical_reports_unchanged:z.literal(true),candidates:z.array(z.object({event_id:z.string().uuid(),date:z.string(),source:z.string(),event_type:z.string(),requested_points:z.number().nonnegative(),requires_completion_confirmation:z.literal(true),evidence_hash:z.string()})).max(500)});
export const xpConfirmSchema=z.object({preview_id:z.string().uuid(),input_hash:z.string().regex(/^[a-f0-9]{64}$/),event_ids:z.array(z.string().uuid()).min(1).max(50),confirmed:z.literal(true)}).strict();
export const xpRepairResult=z.object({awards:z.array(z.object({event_id:z.string().uuid(),points:z.number().nonnegative()})),total_points:z.number().nonnegative(),historical_reports_unchanged:z.literal(true)});
