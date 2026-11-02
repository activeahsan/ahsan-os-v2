import {z} from 'zod';
export const assistantPermissions=z.object({version:z.number().int().positive(),read_records:z.boolean(),explicit_logging:z.boolean(),commitment_changes:z.boolean(),calendar_changes:z.boolean(),note_changes:z.boolean(),corrections:z.boolean(),routine_outreach:z.boolean(),anomaly_questions:z.boolean()}).strict();
export const permissionsOutput=z.object({permissions:assistantPermissions});
export const permissionsInput=z.object({permissions:assistantPermissions,expected_version:z.number().int().positive()}).strict();
