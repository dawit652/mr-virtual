-- The tables, and the functions that move money. Everything is in its own schema, so the service can share
-- a database with another application.
--
-- Money is in santim (1 birr = 100). It only ever moves between accounts, one ledger row per movement:
--
--   bank            what the owner sets aside for the games
--   house           what the rounds' reserves come from and go back to
--   round:<id>      one round's pot: its reserve and the stakes come in, the wins go out, the house gets the rest
--   player:<id>     a player's balance. Nahubet keeps it; here are only the movements between it and the games

CREATE SCHEMA IF NOT EXISTS mr_virtual;

CREATE TABLE IF NOT EXISTS installed (version text NOT NULL);

-- The only clock. Every time the service acts on comes from here, so the servers can't disagree about
-- whether betting is over.
CREATE OR REPLACE FUNCTION game_now() RETURNS timestamptz LANGUAGE sql VOLATILE AS 'SELECT clock_timestamp()';


-- Tables -------------------------------------------------------------------------------------------------

CREATE TABLE IF NOT EXISTS house (
  only_row boolean PRIMARY KEY DEFAULT true CHECK (only_row),
  balance bigint NOT NULL CHECK (balance >= 0)
);

CREATE TABLE IF NOT EXISTS ledger (
  id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  at timestamptz NOT NULL,
  kind text NOT NULL CHECK (kind IN ('bankroll', 'reserve', 'bet', 'win', 'refund', 'release')),
  ref text NOT NULL,   -- the round or bet it is for
  from_account text NOT NULL,
  to_account text NOT NULL CHECK (to_account <> from_account),
  amount bigint NOT NULL CHECK (amount > 0),
  UNIQUE (kind, ref)   -- so nothing can be charged or paid twice
);

CREATE TABLE IF NOT EXISTS rounds (
  id text PRIMARY KEY,
  game text NOT NULL,
  opens_at timestamptz NOT NULL,
  closes_at timestamptz NOT NULL CHECK (closes_at > opens_at),
  settles_at timestamptz NOT NULL CHECK (settles_at >= closes_at),
  setup json NOT NULL,
  odds json NOT NULL,
  nonce text NOT NULL,
  commitment text NOT NULL,
  reserve bigint NOT NULL CHECK (reserve >= 0),
  shares boolean NOT NULL,  -- whether its wins are cut to what is in the pot if they come to more than that
  state text NOT NULL DEFAULT 'undrawn' CHECK (state IN ('undrawn', 'drawn', 'settled', 'void', 'refunded')),
  seed text CHECK ((seed IS NOT NULL) = (state IN ('drawn', 'settled'))),
  outcome json CHECK ((outcome IS NOT NULL) = (state IN ('drawn', 'settled'))),
  cut json CHECK (cut IS NULL OR (shares AND state = 'settled')),  -- if they were: {"from": all wins, "to": the pot}
  UNIQUE (game, opens_at)
);
CREATE INDEX IF NOT EXISTS rounds_unfinished ON rounds (closes_at) WHERE state IN ('undrawn', 'drawn', 'void');

-- How much more each unfinished round can promise to pay out of its reserve. NULL if its wins share the pot: then it
-- never pays more than it has, whatever is bet.
CREATE TABLE IF NOT EXISTS pots (
  round text PRIMARY KEY,
  room bigint CHECK (room >= 0)
) WITH (fillfactor = 50);

-- pending -> open -> won, lost or void     Nahubet took the stake, and the round was played (or was void)
-- pending -> refused                       Nahubet refused the stake, and `refusal` says why
-- pending -> cancelled                     Nahubet's answer wasn't there in time for the draw
CREATE TABLE IF NOT EXISTS bets (
  id uuid PRIMARY KEY,   -- Nahubet knows the bet by it too, so neither side can count it twice
  player uuid NOT NULL,  -- Nahubet's id of the player
  round text NOT NULL,   -- not a foreign key: that would make every bet on a round lock the round's row.
                         -- place_bets checks the round, and rounds are never deleted
  market text NOT NULL,
  selection text NOT NULL,
  terms json NOT NULL,
  stake bigint NOT NULL CHECK (stake > 0),
  max_payout bigint NOT NULL CHECK (max_payout >= stake),
  placed_at timestamptz NOT NULL,
  request_key text NOT NULL,
  request text NOT NULL,
  state text NOT NULL DEFAULT 'pending'
    CHECK (state IN ('pending', 'open', 'refused', 'cancelled', 'won', 'lost', 'void')),
  refusal json CHECK ((refusal IS NOT NULL) = (state = 'refused')),
  payout bigint          -- what the round gives for the bet, stake included
    CHECK ((payout IS NULL) = (state IN ('pending', 'open', 'refused')) AND payout BETWEEN 0 AND max_payout),
  settled_at timestamptz CHECK ((settled_at IS NULL) = (payout IS NULL)),
  -- NULL until Nahubet has confirmed it: what it put into the player's balance for the bet, after tax. If that
  -- was anything, also the balance then, and a number that goes up with every change of it
  paid bigint CHECK (paid IS NULL OR (payout IS NOT NULL AND paid BETWEEN 0 AND max_payout)),
  balance bigint,
  moves bigint CHECK ((moves IS NULL) = (balance IS NULL)),
  UNIQUE (player, request_key)
) WITH (fillfactor = 70);
CREATE INDEX IF NOT EXISTS bets_by_round ON bets (round, player, id);
CREATE INDEX IF NOT EXISTS bets_by_player ON bets (player, id);


-- History can't be rewritten -----------------------------------------------------------------------------

CREATE OR REPLACE FUNCTION refuse_change() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  RAISE EXCEPTION '%', TG_ARGV[0];
END $$;

CREATE OR REPLACE TRIGGER ledger_only_grows BEFORE UPDATE OR DELETE OR TRUNCATE ON ledger
FOR EACH STATEMENT EXECUTE FUNCTION refuse_change('the ledger is only added to');

CREATE OR REPLACE TRIGGER rounds_stay BEFORE DELETE OR TRUNCATE ON rounds
FOR EACH STATEMENT EXECUTE FUNCTION refuse_change('a published round stays');

CREATE OR REPLACE TRIGGER rounds_move_forward BEFORE UPDATE ON rounds FOR EACH ROW
WHEN (
  (OLD.id, OLD.game, OLD.opens_at, OLD.closes_at, OLD.settles_at, OLD.setup::text, OLD.odds::text, OLD.nonce,
   OLD.commitment, OLD.reserve, OLD.shares)
  IS DISTINCT FROM
  (NEW.id, NEW.game, NEW.opens_at, NEW.closes_at, NEW.settles_at, NEW.setup::text, NEW.odds::text, NEW.nonce,
   NEW.commitment, NEW.reserve, NEW.shares)
  OR (OLD.state, NEW.state) NOT IN (('undrawn', 'drawn'), ('undrawn', 'void'), ('drawn', 'settled'),
                                    ('void', 'refunded'))
  OR (OLD.state = 'drawn' AND (OLD.seed, OLD.outcome::text) IS DISTINCT FROM (NEW.seed, NEW.outcome::text)))
EXECUTE FUNCTION refuse_change('a published round can only be drawn and settled, or voided and refunded');

CREATE OR REPLACE TRIGGER bets_stay BEFORE DELETE OR TRUNCATE ON bets
FOR EACH STATEMENT EXECUTE FUNCTION refuse_change('a placed bet stays');

CREATE OR REPLACE TRIGGER bets_move_forward BEFORE UPDATE ON bets FOR EACH ROW
WHEN (
  (OLD.id, OLD.player, OLD.round, OLD.market, OLD.selection, OLD.terms::text, OLD.stake, OLD.max_payout,
   OLD.placed_at, OLD.request_key, OLD.request)
  IS DISTINCT FROM
  (NEW.id, NEW.player, NEW.round, NEW.market, NEW.selection, NEW.terms::text, NEW.stake, NEW.max_payout,
   NEW.placed_at, NEW.request_key, NEW.request)
  OR ((OLD.state, NEW.state) NOT IN (('pending', 'open'), ('pending', 'refused'), ('pending', 'cancelled'),
                                     ('open', 'won'), ('open', 'lost'), ('open', 'void'))
      -- once it is settled, only what Nahubet paid for it is still to come
      AND (OLD.state <> NEW.state OR OLD.payout IS NULL OR OLD.paid IS NOT NULL
           OR (OLD.payout, OLD.settled_at) IS DISTINCT FROM (NEW.payout, NEW.settled_at))))
EXECUTE FUNCTION refuse_change('a bet is settled once and never changed');


-- Money --------------------------------------------------------------------------------------------------

-- Makes p_total what the owner has set aside for the games in all, which is the most they can ever lose. If
-- that is less than before, the difference goes back to the bank as far as the house has it.
CREATE OR REPLACE FUNCTION set_bankroll(p_total bigint) RETURNS void LANGUAGE plpgsql AS $$
DECLARE
  has bigint;
  so_far bigint;
  times bigint;
  change bigint;
BEGIN
  INSERT INTO house (balance) VALUES (0) ON CONFLICT DO NOTHING;
  SELECT balance INTO has FROM house FOR UPDATE;
  SELECT COALESCE(sum(CASE to_account WHEN 'house' THEN amount ELSE -amount END), 0), count(*) INTO so_far, times
  FROM ledger WHERE kind = 'bankroll';
  change := GREATEST(p_total - so_far, -has);
  IF change <> 0 THEN
    UPDATE house SET balance = balance + change;
    INSERT INTO ledger (at, kind, ref, from_account, to_account, amount)
    VALUES (game_now(), 'bankroll', times + 1, CASE WHEN change > 0 THEN 'bank' ELSE 'house' END,
            CASE WHEN change > 0 THEN 'house' ELSE 'bank' END, abs(change));
  END IF;
END $$;

-- Sets aside p_share of the house's balance as the round's reserve. False if the round was already there.
CREATE OR REPLACE FUNCTION publish_round(
  p_id text, p_game text, p_opens_at timestamptz, p_closes_at timestamptz, p_settles_at timestamptz, p_setup json,
  p_odds json, p_nonce text, p_commitment text, p_share numeric, p_shares boolean
) RETURNS boolean LANGUAGE plpgsql AS $$
DECLARE
  aside bigint;
BEGIN
  SELECT trunc(balance * p_share) INTO aside FROM house FOR UPDATE;
  INSERT INTO rounds (id, game, opens_at, closes_at, settles_at, setup, odds, nonce, commitment, reserve, shares)
  VALUES (p_id, p_game, p_opens_at, p_closes_at, p_settles_at, p_setup, p_odds, p_nonce, p_commitment, aside, p_shares)
  ON CONFLICT DO NOTHING;
  IF NOT FOUND THEN
    RETURN false;
  END IF;
  INSERT INTO pots (round, room) VALUES (p_id, CASE WHEN NOT p_shares THEN aside END);
  IF aside > 0 THEN
    UPDATE house SET balance = balance - aside;
    INSERT INTO ledger (at, kind, ref, from_account, to_account, amount)
    VALUES (game_now(), 'reserve', p_id, 'house', 'round:' || p_id, aside);
  END IF;
  RETURN true;
END $$;

-- Records a group of bets, whose stakes the caller then asks Nahubet for. Returns a row for each, in order: the
-- bet with result 'new', or 'repeat' if an earlier request with this key placed it, or else why it can't be taken.
-- The caller has worked out the odds from the round, and says when each bet arrived. That is what counts: in a rush
-- a bet may wait for a moment before it gets here, and nothing is known about the result until the draw.
CREATE OR REPLACE FUNCTION place_bets(
  p_bets json, p_round_limit bigint, p_most_bets integer, OUT result text, OUT bet bets
) RETURNS SETOF record LANGUAGE plpgsql AS $$
DECLARE
  b record;
  live record;
  mine record;
  this_moment timestamptz;
BEGIN
  -- All the locks come first and in one order, so that two groups never wait for each other. One player's
  -- bets are taken one at a time.
  PERFORM pg_advisory_xact_lock(28020, h)
  FROM (SELECT DISTINCT hashtext(player) AS h FROM json_to_recordset(p_bets) x (player text) ORDER BY h) players;
  -- Bets share this lock and the draw takes it alone. So the draw waits for the bets already past this line,
  -- and bets that come after it find the round drawn. The time is read after any wait.
  PERFORM pg_advisory_xact_lock_shared(28019, h)
  FROM (SELECT DISTINCT hashtext(round) AS h FROM json_to_recordset(p_bets) x (round text) ORDER BY h) rounds;
  PERFORM 1 FROM pots WHERE round IN (SELECT x.round FROM json_to_recordset(p_bets) x (round text))
  ORDER BY round FOR UPDATE;
  this_moment := game_now();

  FOR b IN SELECT * FROM json_to_recordset(p_bets) x (id uuid, player uuid, key text, request text, round text,
                                                      market text, selection text, terms json, stake bigint,
                                                      max_payout bigint, arrived timestamptz)
  LOOP
    b.arrived := LEAST(b.arrived, this_moment);
    SELECT * INTO bet FROM bets WHERE player = b.player AND request_key = b.key;
    IF FOUND THEN
      result := CASE WHEN bet.request = b.request THEN 'repeat' ELSE 'key_reused' END;
      RETURN NEXT;
      CONTINUE;
    END IF;

    SELECT state, opens_at, closes_at, (SELECT room FROM pots WHERE round = b.round) AS room INTO live
    FROM rounds WHERE id = b.round;
    SELECT count(*) AS n, COALESCE(sum(max_payout) FILTER (WHERE state IN ('pending', 'open')), 0) AS most INTO mine
    FROM bets WHERE round = b.round AND player = b.player;
    result := CASE
      WHEN live.state IS NULL THEN 'unknown_round'
      WHEN live.state <> 'undrawn' OR b.arrived >= live.closes_at THEN 'closed'
      WHEN b.arrived < live.opens_at THEN 'not_open'
      WHEN mine.n >= p_most_bets THEN 'too_many'
      WHEN mine.most + b.max_payout > p_round_limit THEN 'round_limit'
      WHEN live.room < b.max_payout - b.stake THEN 'house_limit'
      ELSE 'new'
    END;
    IF result = 'new' THEN
      -- The house's share of the most this bet can pay is kept for it from now on.
      UPDATE pots SET room = room - (b.max_payout - b.stake) WHERE round = b.round;
      INSERT INTO bets (id, player, round, market, selection, terms, stake, max_payout, placed_at, request_key,
                        request)
      VALUES (b.id, b.player, b.round, b.market, b.selection, b.terms, b.stake, b.max_payout, b.arrived, b.key,
              b.request)
      RETURNING * INTO bet;
    END IF;
    RETURN NEXT;
  END LOOP;
END $$;

-- Puts Nahubet's answers on the bets that were waiting for them: `refusal` is null for a stake it took. Returns
-- the bets as they are now, which for one that was answered or cancelled in the meantime is what it was already.
CREATE OR REPLACE FUNCTION answer_bets(p_answers json) RETURNS SETOF bets LANGUAGE plpgsql AS $$
BEGIN
  PERFORM 1 FROM pots WHERE round IN (
    SELECT b.round FROM json_to_recordset(p_answers) a (id uuid, refusal json) JOIN bets b ON b.id = a.id
    WHERE a.refusal IS NOT NULL)
  ORDER BY round FOR UPDATE;
  PERFORM 1 FROM bets WHERE id IN (SELECT a.id FROM json_to_recordset(p_answers) a (id uuid))
  ORDER BY id FOR UPDATE;

  WITH refused AS (
    UPDATE bets b SET state = 'refused', refusal = a.refusal
    FROM json_to_recordset(p_answers) a (id uuid, refusal json)
    WHERE b.id = a.id AND a.refusal IS NOT NULL AND b.state = 'pending'
    RETURNING b.round, b.max_payout - b.stake AS risk)
  UPDATE pots p SET room = room + r.risk
  FROM (SELECT round, sum(risk)::bigint AS risk FROM refused GROUP BY round) r WHERE p.round = r.round;

  WITH opened AS (
    UPDATE bets b SET state = 'open' FROM json_to_recordset(p_answers) a (id uuid, refusal json)
    WHERE b.id = a.id AND a.refusal IS NULL AND b.state = 'pending'
    RETURNING b.*)
  INSERT INTO ledger (at, kind, ref, from_account, to_account, amount)
  SELECT game_now(), 'bet', id, 'player:' || player, 'round:' || round, stake FROM opened;

  RETURN QUERY SELECT * FROM bets WHERE id IN (SELECT a.id FROM json_to_recordset(p_answers) a (id uuid));
END $$;

-- For the draw, which holds the round's lock alone: takes the round's bets that Nahubet hasn't answered for out of
-- the game. Their stakes never came into the pot; Nahubet is told to give back what it may have taken.
CREATE OR REPLACE FUNCTION cancel_pending(p_round text) RETURNS void LANGUAGE plpgsql AS $$
BEGIN
  PERFORM 1 FROM bets WHERE round = p_round AND state = 'pending' ORDER BY id FOR UPDATE;
  UPDATE bets SET state = 'cancelled', payout = 0, settled_at = game_now() WHERE round = p_round AND state = 'pending';
END $$;

-- Settles these open bets, all or none: p_states and p_payouts go with p_ids.
CREATE OR REPLACE FUNCTION settle_bets(p_ids uuid[], p_states text[], p_payouts bigint[]) RETURNS void
LANGUAGE plpgsql AS $$
DECLARE
  settled_now timestamptz := game_now();
  n integer;
BEGIN
  UPDATE bets b SET state = v.state, payout = v.payout, settled_at = settled_now
  FROM unnest(p_ids, p_states, p_payouts) v (id, state, payout) WHERE b.id = v.id AND b.state = 'open';
  GET DIAGNOSTICS n = ROW_COUNT;
  IF n <> cardinality(p_ids) THEN
    RAISE EXCEPTION 'only % of these % bets were open', n, cardinality(p_ids);
  END IF;
  INSERT INTO ledger (at, kind, ref, from_account, to_account, amount)
  SELECT settled_now, CASE state WHEN 'won' THEN 'win' ELSE 'refund' END, id, 'round:' || round, 'player:' || player,
         payout
  FROM bets WHERE id = ANY (p_ids) AND payout > 0;
END $$;

-- Once every bet on the round is settled, returns what is left in its pot to the house. p_cut says how the wins were
-- cut, if they were.
CREATE OR REPLACE FUNCTION finish_round(p_round text, p_cut json) RETURNS void LANGUAGE plpgsql AS $$
DECLARE
  was text;
  pot bigint;
BEGIN
  SELECT state, reserve INTO was, pot FROM rounds WHERE id = p_round FOR NO KEY UPDATE;
  IF EXISTS (SELECT 1 FROM bets WHERE round = p_round AND state IN ('pending', 'open')) THEN
    RAISE EXCEPTION '% still has open bets', p_round;
  END IF;
  UPDATE rounds SET state = CASE was WHEN 'drawn' THEN 'settled' ELSE 'refunded' END, cut = p_cut WHERE id = p_round;
  SELECT pot + COALESCE(sum(stake - payout), 0) INTO pot
  FROM bets WHERE round = p_round AND state IN ('won', 'lost', 'void');
  IF pot > 0 THEN
    INSERT INTO ledger (at, kind, ref, from_account, to_account, amount)
    VALUES (game_now(), 'release', p_round, 'round:' || p_round, 'house', pot);
    UPDATE house SET balance = balance + pot;
  END IF;
  DELETE FROM pots WHERE round = p_round;
END $$;
