-- Assignments that are no registers (#519): `y` has no clock, and the crossing
-- of `a_q` is where the process reads `y`.
library ieee; use ieee.std_logic_1164.all;
entity comb is
  port (clk_a, clk_b, sel, d : in std_logic; q : out std_logic);
end entity;
architecture r of comb is
  signal a_q, y : std_logic;
begin
  a_q <= d when rising_edge(clk_a);
  y <= a_q when sel = '1' else '0';
  process (clk_b) begin
    if rising_edge(clk_b) then q <= y; end if;
  end process;
end architecture;
