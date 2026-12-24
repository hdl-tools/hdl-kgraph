-- #548: a VHDL process records no register transfers, so its crossings read
-- "unknown", whichever part of the register it takes.
library ieee;
use ieee.std_logic_1164.all;
entity vhdl_element is
  port (ca, cb : in std_logic; d : in std_logic_vector(7 downto 0); o : out std_logic);
end entity;
architecture rtl of vhdl_element is
  signal a_q : std_logic_vector(7 downto 0);
  signal w, s : std_logic;
begin
  process (ca) begin
    if rising_edge(ca) then a_q <= d; end if;
  end process;
  w <= a_q(1);
  process (cb) begin
    if rising_edge(cb) then s <= w; o <= s; end if;
  end process;
end architecture;
