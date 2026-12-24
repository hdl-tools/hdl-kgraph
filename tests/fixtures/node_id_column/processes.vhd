-- #489: four processes on one line; the last one reads a_q on clk_b.
library ieee;
use ieee.std_logic_1164.all;
entity t is
  port (clk_a, clk_b, da, db, dc, dd : in std_logic;
        w, x, y, z : out std_logic);
end entity;
architecture rtl of t is
  signal a_q : std_logic;
begin
  p_a : process (clk_a) begin if rising_edge(clk_a) then a_q <= da; end if; end process;
/* größe */	process (clk_b) begin if rising_edge(clk_b) then w <= db; end if; end process; process (clk_b) begin if rising_edge(clk_b) then x <= dc; end if; end process; process (clk_a) begin if rising_edge(clk_a) then y <= dd; end if; end process; process (clk_b) begin if rising_edge(clk_b) then z <= a_q; end if; end process;
end architecture;
