-- Milestone M2: Idempotent Medallion Schema Initialization
-- Creates bronze, silver, and gold schemas without dropping existing objects.

CREATE SCHEMA IF NOT EXISTS bronze;
CREATE SCHEMA IF NOT EXISTS silver;
CREATE SCHEMA IF NOT EXISTS gold;
