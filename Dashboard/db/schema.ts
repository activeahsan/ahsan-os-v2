import { sqliteTable, text, integer, primaryKey } from 'drizzle-orm/sqlite-core';
export const profiles = sqliteTable('profiles', { userId: text('user_id').primaryKey(), data: text('data').notNull(), revision: integer('revision').notNull().default(1) });
export const records = sqliteTable('records', { userId: text('user_id').notNull(), id: text('id').notNull(), date: text('date').notNull(), data: text('data').notNull(), revision: integer('revision').notNull().default(1) }, t=>[primaryKey({columns:[t.userId,t.id]})]);
