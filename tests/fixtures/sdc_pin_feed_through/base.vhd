-- #518: a_q (ca) reaches y (cb) straight through u, an inverter.
library ieee;
use ieee.std_logic_1164.all;

entity pass is port (d : in std_logic; q : out std_logic); end entity;
architecture rtl of pass is begin
  q <= not d;
end architecture;

library ieee;
use ieee.std_logic_1164.all;

entity top is port (ca, cb, d : in std_logic; y : out std_logic); end entity;
architecture rtl of top is
  signal a_q, m, w : std_logic;
begin
  process (ca) begin
    if rising_edge(ca) then a_q <= d; end if;
  end process;
  u : entity work.pass port map (d => a_q, q => m);
  w <= m xor d;
  process (cb) begin
    if rising_edge(cb) then y <= w; end if;
  end process;
end architecture;
