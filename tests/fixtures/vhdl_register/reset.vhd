-- `rst_a_n` is launched by clk_a and resets a register of clk_b (#519).
library ieee; use ieee.std_logic_1164.all;
entity rdc is
  port (clk_a, clk_b, rst_n, d : in std_logic; q : out std_logic);
end entity;
architecture r of rdc is
  signal rst_a_n : std_logic;
begin
  rst_a_n <= rst_n when rising_edge(clk_a);
  q <= '0' when rst_a_n = '0' else d when rising_edge(clk_b);
end architecture;
