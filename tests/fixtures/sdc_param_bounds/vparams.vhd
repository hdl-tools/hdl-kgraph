-- #370: VHDL generic-bounded for ... generate loop.
library ieee;
use ieee.std_logic_1164.all;

entity vsync is
  port (clk, d : in std_logic; q : out std_logic);
end entity;

architecture rtl of vsync is
begin
  process (clk)
  begin
    if rising_edge(clk) then
      q <= d;
    end if;
  end process;
end architecture;

library ieee;
use ieee.std_logic_1164.all;

entity vtop is
  generic (N : integer := 2);
  port (clk_a, clk_b, d : in std_logic; q : out std_logic_vector(1 downto 0));
end entity;

architecture rtl of vtop is
  signal a_q : std_logic;
begin
  process (clk_a)
  begin
    if rising_edge(clk_a) then
      a_q <= d;
    end if;
  end process;

  gen_v : for i in 0 to N - 1 generate
    u_sync : entity work.vsync port map (clk => clk_b, d => a_q, q => q(i));
  end generate;
end architecture;
