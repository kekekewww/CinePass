-- Run on a stopped site's database before opening it with RC2 or older code.
-- Data and tables stay as they are. Starting the new version adds the guards again.
BEGIN IMMEDIATE;
DROP TRIGGER IF EXISTS price_show_fixed_v1;
DROP TRIGGER IF EXISTS seat_hall_fixed_v1;
DROP TRIGGER IF EXISTS show_hall_fixed_v1;
DROP TRIGGER IF EXISTS show_seat_insert_v1;
DROP TRIGGER IF EXISTS show_seat_state_v1;
DROP TRIGGER IF EXISTS order_insert_v1;
DROP TRIGGER IF EXISTS order_fixed_v1;
DROP TRIGGER IF EXISTS order_state_v1;
DROP TRIGGER IF EXISTS order_paid_v1;
DROP TRIGGER IF EXISTS item_insert_v1;
DROP TRIGGER IF EXISTS item_fixed_v1;
DROP TRIGGER IF EXISTS payment_insert_v1;
DROP TRIGGER IF EXISTS payment_fixed_v1;
DROP TRIGGER IF EXISTS ticket_insert_v1;
DROP TRIGGER IF EXISTS ticket_fixed_v1;
DROP TRIGGER IF EXISTS price_show_fixed_insert_v1;
DROP TRIGGER IF EXISTS seat_hall_fixed_insert_v1;
DROP TRIGGER IF EXISTS show_hall_fixed_insert_v1;
COMMIT;
