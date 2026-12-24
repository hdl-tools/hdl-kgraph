-- A register on `cb` that tests its clock edge without an edge function (#646).
-- `a_q` is launched by ca. The tests replace the process on `cb`.
library ieee;
use ieee.std_logic_1164.all;
entity top is
  port (ca, cb, rst_n, d, en : in std_logic; q, p : out std_logic);
end entity;
architecture rtl of top is
  signal a_q, m : std_logic;
begin
  process (ca) begin
    if rising_edge(ca) then
      a_q <= d;
    end if;
  end process;
  process (cb) begin if cb'event and cb = '1' then q <= a_q; end if; end process;
end architecture;
