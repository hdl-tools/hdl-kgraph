-- #429: comb.sv in VHDL (a port of mode "in").
library ieee;
use ieee.std_logic_1164.all;

entity leaf is
  port (cb, d : in std_logic; q : out std_logic);
end entity;

architecture rtl of leaf is
  signal t : std_logic;
begin
  t <= not d;
  process (cb) begin
    if rising_edge(cb) then q <= t; end if;
  end process;
end architecture;

library ieee;
use ieee.std_logic_1164.all;

entity top is
  port (ca, cb, d0 : in std_logic; q0 : out std_logic);
end entity;

architecture rtl of top is
  signal x : std_logic;
begin
  process (ca) begin
    if rising_edge(ca) then x <= d0; end if;
  end process;
  u : entity work.leaf port map (cb => cb, d => x, q => q0);
end architecture;
