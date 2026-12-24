-- #548: reads a bit of a SystemVerilog register by an external name.
library ieee;
use ieee.std_logic_1164.all;
entity watch is
  port (clk : in std_logic; q : out std_logic);
end entity;
architecture rtl of watch is
begin
  process (clk)
  begin
    if rising_edge(clk) then
      q <= <<signal .top.u_ext.ext_q : std_logic_vector(7 downto 0)>>(2);
    end if;
  end process;
end architecture;
