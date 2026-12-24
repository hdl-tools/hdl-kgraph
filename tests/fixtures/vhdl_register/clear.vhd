-- `kill` is synchronized to clk_b (#519). As an asynchronous clear of `q` it
-- qualifies no data; as the clock enable of `e` it does.
library ieee; use ieee.std_logic_1164.all;
entity clear is
  port (clk_a, clk_b, req, d : in std_logic; q, e : out std_logic);
end entity;
architecture r of clear is
  signal req_q, a_q, e_q, meta, kill : std_logic;
begin
  req_q <= req when rising_edge(clk_a);
  a_q <= d when rising_edge(clk_a);
  e_q <= d when rising_edge(clk_a);
  meta <= req_q when rising_edge(clk_b);
  kill <= meta when rising_edge(clk_b);
  q <= '0' when kill = '1' else a_q when rising_edge(clk_b);
  e <= e_q when rising_edge(clk_b) and kill = '1';
end architecture;
