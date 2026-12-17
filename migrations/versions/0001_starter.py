"""Starter schema with immutable publication payloads."""
from alembic import op

revision = "0001"
down_revision = None
branch_labels = None
depends_on = None

DDL = [
    'CREATE TABLE audit_events (\n\tid UUID NOT NULL, \n\tactor_id BIGINT NOT NULL, \n\taction VARCHAR(40) NOT NULL, \n\tsubject VARCHAR(80) NOT NULL, \n\tcreated_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL, \n\tPRIMARY KEY (id)\n)',
    "CREATE TABLE plans (\n\tcode VARCHAR(12) NOT NULL, \n\tagent_limit INTEGER NOT NULL, \n\tcan_publish BOOLEAN NOT NULL, \n\tcan_use_api BOOLEAN NOT NULL, \n\towner_funded_reserved BOOLEAN DEFAULT 'false' NOT NULL, \n\tPRIMARY KEY (code)\n)",
    'CREATE TABLE users (\n\tid BIGINT NOT NULL, \n\tlanguage VARCHAR(2) NOT NULL, \n\tplan VARCHAR(12) NOT NULL, \n\trestricted BOOLEAN NOT NULL, \n\tmodel VARCHAR(200), \n\tactive_agent UUID, \n\tcreated_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL, \n\tPRIMARY KEY (id), \n\tFOREIGN KEY(plan) REFERENCES plans (code)\n)',
    'CREATE TABLE agents (\n\tid UUID NOT NULL, \n\towner_id BIGINT NOT NULL, \n\tname VARCHAR(60) NOT NULL, \n\tconfig JSONB NOT NULL, \n\timported_public_id UUID, \n\tlast_interaction TIMESTAMP WITH TIME ZONE, \n\tcreated_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL, \n\tPRIMARY KEY (id), \n\tUNIQUE (id, owner_id), \n\tFOREIGN KEY(owner_id) REFERENCES users (id) ON DELETE CASCADE\n)',
    'CREATE INDEX ix_agents_owner_id ON agents (owner_id)',
    'CREATE TABLE api_credentials (\n\tuser_id BIGINT NOT NULL, \n\tciphertext TEXT NOT NULL, \n\tcreated_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL, \n\tPRIMARY KEY (user_id), \n\tFOREIGN KEY(user_id) REFERENCES users (id) ON DELETE CASCADE\n)',
    'CREATE TABLE conversations (\n\tid UUID NOT NULL, \n\tagent_id UUID NOT NULL, \n\towner_id BIGINT NOT NULL, \n\tchannel VARCHAR(8) NOT NULL, \n\tscope VARCHAR(70) NOT NULL, \n\tsummary TEXT NOT NULL, \n\tsummary_through BIGINT NOT NULL, \n\tcreated_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL, \n\tPRIMARY KEY (id), \n\tFOREIGN KEY(agent_id, owner_id) REFERENCES agents (id, owner_id) ON DELETE CASCADE, \n\tUNIQUE (agent_id, channel, scope)\n)',
    'CREATE INDEX ix_conversations_owner ON conversations (owner_id, agent_id)',
    'CREATE TABLE external_tokens (\n\tid UUID NOT NULL, \n\towner_id BIGINT NOT NULL, \n\tagent_id UUID NOT NULL, \n\tdigest VARCHAR(64) NOT NULL, \n\trevoked BOOLEAN NOT NULL, \n\texpires_at TIMESTAMP WITH TIME ZONE NOT NULL, \n\tper_minute INTEGER NOT NULL, \n\tdaily_requests INTEGER NOT NULL, \n\tdaily_microdollars BIGINT NOT NULL, \n\tcreated_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL, \n\tPRIMARY KEY (id), \n\tFOREIGN KEY(agent_id, owner_id) REFERENCES agents (id, owner_id) ON DELETE CASCADE, \n\tUNIQUE (digest)\n)',
    'CREATE INDEX ix_tokens_owner ON external_tokens (owner_id, agent_id)',
    'CREATE TABLE knowledge_documents (\n\tid UUID NOT NULL, \n\tagent_id UUID NOT NULL, \n\tfilename VARCHAR(180) NOT NULL, \n\tdigest VARCHAR(64) NOT NULL, \n\tcreated_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL, \n\tPRIMARY KEY (id), \n\tUNIQUE (agent_id, digest), \n\tUNIQUE (id, agent_id), \n\tFOREIGN KEY(agent_id) REFERENCES agents (id) ON DELETE CASCADE\n)',
    'CREATE INDEX ix_knowledge_documents_agent_id ON knowledge_documents (agent_id)',
    'CREATE TABLE publications (\n\tid UUID NOT NULL, \n\tcreator_id BIGINT NOT NULL, \n\tagent_id UUID, \n\tcategory VARCHAR(24) NOT NULL, \n\tcreator_label VARCHAR(64) NOT NULL, \n\thidden BOOLEAN NOT NULL, \n\tcreated_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL, \n\tPRIMARY KEY (id), \n\tFOREIGN KEY(creator_id) REFERENCES users (id) ON DELETE CASCADE, \n\tUNIQUE (agent_id), \n\tFOREIGN KEY(agent_id) REFERENCES agents (id) ON DELETE SET NULL\n)',
    'CREATE INDEX ix_publications_creator_id ON publications (creator_id)',
    'CREATE TABLE agent_imports (\n\tpublication_id UUID NOT NULL, \n\tuser_id BIGINT NOT NULL, \n\tcreated_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL, \n\tPRIMARY KEY (publication_id, user_id), \n\tFOREIGN KEY(publication_id) REFERENCES publications (id) ON DELETE CASCADE, \n\tFOREIGN KEY(user_id) REFERENCES users (id) ON DELETE CASCADE\n)',
    "CREATE TABLE memories (\n\tid UUID NOT NULL, \n\tagent_id UUID NOT NULL, \n\tkind VARCHAR(24) NOT NULL, \n\tbody TEXT NOT NULL, \n\tenabled BOOLEAN NOT NULL, \n\tdocument_id UUID, \n\tembedding VECTOR(1536), \n\tembedding_model VARCHAR(200), \n\tcreated_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL, \n\tPRIMARY KEY (id), \n\tFOREIGN KEY(document_id, agent_id) REFERENCES knowledge_documents (id, agent_id) ON DELETE CASCADE, \n\tCONSTRAINT ck_memory_kind CHECK (kind IN ('fact','rule','preference','personality','example','document','summary','correction','candidate')), \n\tFOREIGN KEY(agent_id) REFERENCES agents (id) ON DELETE CASCADE\n)",
    'CREATE INDEX ix_memories_agent ON memories (agent_id, enabled, created_at)',
    "CREATE TABLE messages (\n\tid BIGSERIAL NOT NULL, \n\tconversation_id UUID NOT NULL, \n\trole VARCHAR(12) NOT NULL, \n\tbody TEXT NOT NULL, \n\tcreated_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL, \n\tPRIMARY KEY (id), \n\tCONSTRAINT ck_message_role CHECK (role IN ('user','assistant')), \n\tFOREIGN KEY(conversation_id) REFERENCES conversations (id) ON DELETE CASCADE\n)",
    'CREATE INDEX ix_messages_history ON messages (conversation_id, id)',
    'CREATE TABLE moderation_reports (\n\tid UUID NOT NULL, \n\tpublication_id UUID NOT NULL, \n\treporter_id BIGINT NOT NULL, \n\treason VARCHAR(350) NOT NULL, \n\tstatus VARCHAR(16) NOT NULL, \n\tcreated_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL, \n\tPRIMARY KEY (id), \n\tUNIQUE (publication_id, reporter_id), \n\tFOREIGN KEY(publication_id) REFERENCES publications (id) ON DELETE CASCADE, \n\tFOREIGN KEY(reporter_id) REFERENCES users (id) ON DELETE CASCADE\n)',
    "CREATE TABLE published_versions (\n\tid UUID NOT NULL, \n\tpublication_id UUID NOT NULL, \n\tnumber INTEGER NOT NULL, \n\tsnapshot JSONB NOT NULL, \n\treview VARCHAR(12) NOT NULL, \n\treviewed_at TIMESTAMP WITH TIME ZONE, \n\tcreated_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL, \n\tPRIMARY KEY (id), \n\tUNIQUE (publication_id, number), \n\tCONSTRAINT ck_version_review CHECK (review IN ('pending','approved','rejected')), \n\tFOREIGN KEY(publication_id) REFERENCES publications (id) ON DELETE CASCADE\n)",
    'CREATE INDEX ix_published_versions_publication_id ON published_versions (publication_id)',
    'CREATE TABLE ratings (\n\tpublication_id UUID NOT NULL, \n\tuser_id BIGINT NOT NULL, \n\tstars INTEGER NOT NULL, \n\tcreated_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL, \n\tPRIMARY KEY (publication_id, user_id), \n\tCONSTRAINT ck_rating_stars CHECK (stars BETWEEN 1 AND 5), \n\tFOREIGN KEY(publication_id) REFERENCES publications (id) ON DELETE CASCADE, \n\tFOREIGN KEY(user_id) REFERENCES users (id) ON DELETE CASCADE\n)',
    'CREATE TABLE usage (\n\tid UUID NOT NULL, \n\towner_id BIGINT NOT NULL, \n\tagent_id UUID, \n\tpublication_id UUID, \n\tconversation_id UUID, \n\ttoken_id UUID, \n\tmodel VARCHAR(200) NOT NULL, \n\tprompt_tokens INTEGER, \n\tcompletion_tokens INTEGER, \n\treserve_microdollars BIGINT NOT NULL, \n\tstate VARCHAR(12) NOT NULL, \n\tcreated_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL, \n\tPRIMARY KEY (id), \n\tFOREIGN KEY(owner_id) REFERENCES users (id) ON DELETE CASCADE, \n\tFOREIGN KEY(agent_id) REFERENCES agents (id) ON DELETE SET NULL, \n\tFOREIGN KEY(publication_id) REFERENCES publications (id) ON DELETE SET NULL, \n\tFOREIGN KEY(conversation_id) REFERENCES conversations (id) ON DELETE SET NULL, \n\tFOREIGN KEY(token_id) REFERENCES external_tokens (id) ON DELETE SET NULL\n)',
    'CREATE INDEX ix_usage_owner_time ON usage (owner_id, created_at)',
    'CREATE INDEX ix_usage_publication_time ON usage (publication_id, created_at)',
    'CREATE INDEX ix_usage_token_time ON usage (token_id, created_at)',
    'CREATE TABLE feedback (\n\tmessage_id BIGINT NOT NULL, \n\tuser_id BIGINT NOT NULL, \n\tvote INTEGER NOT NULL, \n\tcreated_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL, \n\tPRIMARY KEY (message_id), \n\tCONSTRAINT ck_feedback_vote CHECK (vote IN (-1,1)), \n\tFOREIGN KEY(message_id) REFERENCES messages (id) ON DELETE CASCADE, \n\tFOREIGN KEY(user_id) REFERENCES users (id) ON DELETE CASCADE\n)',
    "CREATE INDEX ix_memories_lexical ON memories USING gin (to_tsvector('simple', body)) WHERE enabled",
    "CREATE FUNCTION tokenai_immutable_snapshot() RETURNS trigger LANGUAGE plpgsql AS $$\nBEGIN\n IF NEW.id IS DISTINCT FROM OLD.id OR NEW.publication_id IS DISTINCT FROM OLD.publication_id\n OR NEW.number IS DISTINCT FROM OLD.number OR NEW.snapshot IS DISTINCT FROM OLD.snapshot\n OR NEW.created_at IS DISTINCT FROM OLD.created_at THEN\n   RAISE EXCEPTION 'published snapshot is immutable';\n END IF;\n RETURN NEW;\nEND $$",
    'CREATE TRIGGER tokenai_snapshot_immutable BEFORE UPDATE ON published_versions FOR EACH ROW EXECUTE FUNCTION tokenai_immutable_snapshot()',
    "INSERT INTO plans(code,agent_limit,can_publish,can_use_api,owner_funded_reserved) VALUES ('free',5,false,false,false),('premium',25,true,true,false)",
]

def upgrade():
    op.execute("CREATE EXTENSION IF NOT EXISTS vector")
    for statement in DDL:
        op.execute(statement)


def downgrade():
    op.drop_table('feedback')
    op.drop_table('usage')
    op.drop_table('ratings')
    op.drop_table('published_versions')
    op.drop_table('moderation_reports')
    op.drop_table('messages')
    op.drop_table('memories')
    op.drop_table('agent_imports')
    op.drop_table('publications')
    op.drop_table('knowledge_documents')
    op.drop_table('external_tokens')
    op.drop_table('conversations')
    op.drop_table('api_credentials')
    op.drop_table('agents')
    op.drop_table('users')
    op.drop_table('plans')
    op.drop_table('audit_events')
    op.execute("DROP FUNCTION IF EXISTS tokenai_immutable_snapshot()")
