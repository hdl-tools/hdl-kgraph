-- The clocks come in on ports told apart by case only, \Clk\ and \clk\, under
-- an extended instance; \N\ goes from \Clk\ to \clk\.
library ieee; use ieee.std_logic_1164.all;
entity leaf is port (\Clk\, \clk\, d, \Sel\ : in std_logic; q : out std_logic); end entity;
architecture rtl of leaf is
  signal \N\ : std_logic;
begin
  process (\Clk\) begin if rising_edge(\Clk\) then \N\ <= d; end if; end process;
  process (\clk\) begin if rising_edge(\clk\) then q <= \N\; end if; end process;
end architecture;
library ieee; use ieee.std_logic_1164.all;
entity top is port (\CA\, \ca\, d0, \Sel\ : in std_logic; q0 : out std_logic); end entity;
architecture rtl of top is
begin
  \U_X\ : entity work.leaf
    port map (\Clk\ => \CA\, \clk\ => \ca\, d => d0, \Sel\ => \Sel\, q => q0);
end architecture;
