-- #508: the target of a positional list with a blank is a VHDL entity.
library ieee;
use ieee.std_logic_1164.all;
entity cap is
  port (en, clk, d : in std_logic; q : out std_logic);
end;
architecture rtl of cap is
begin
  process (clk) begin
    if rising_edge(clk) then q <= d; end if;
  end process;
end;
