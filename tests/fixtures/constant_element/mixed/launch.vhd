-- #548: a VHDL register, read in SystemVerilog.
library ieee;
use ieee.std_logic_1164.all;
entity launch is
  port (ca, cb : in std_logic; d : in std_logic_vector(7 downto 0); o : out std_logic);
end entity;
architecture rtl of launch is
  signal a_q : std_logic_vector(7 downto 0);
begin
  process (ca) begin
    if rising_edge(ca) then a_q <= d; end if;
  end process;
  u_pick : entity work.pick port map (clk => cb, p => a_q, o => o);
end architecture;
