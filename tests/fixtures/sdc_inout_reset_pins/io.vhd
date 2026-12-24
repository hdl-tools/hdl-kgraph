-- #522: a_q (ca) crosses into q (cb) past the inout pin u/d and an inverter.
library ieee;
use ieee.std_logic_1164.all;

entity io is port (d : inout std_logic; cb : in std_logic; q : out std_logic); end entity;
architecture rtl of io is
  signal t : std_logic;
begin
  t <= not d;
  process (cb) begin
    if rising_edge(cb) then q <= t; end if;
  end process;
end architecture;

library ieee;
use ieee.std_logic_1164.all;

entity top is port (ca, cb, i : in std_logic; q0 : out std_logic); end entity;
architecture rtl of top is
  signal a_q : std_logic;
begin
  process (ca) begin
    if rising_edge(ca) then a_q <= i; end if;
  end process;
  u : entity work.io port map (d => a_q, cb => cb, q => q0);
end architecture;
