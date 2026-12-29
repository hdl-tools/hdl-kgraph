-- #820: the same in VHDL. Pass 1 finds this reset by name only, and the RDC
-- view does not report it, so the CDC crossing stays listed.
library ieee;
use ieee.std_logic_1164.all;

entity vtop is
  port (clka, clkb, rst_in_n, d : in std_logic; q : out std_logic);
end entity;

architecture rtl of vtop is
  signal rst_a_n : std_logic;
begin
  process (clka, rst_in_n)
  begin
    if rst_in_n = '0' then
      rst_a_n <= '0';
    elsif rising_edge(clka) then
      rst_a_n <= '1';
    end if;
  end process;

  process (clkb, rst_a_n)
  begin
    if rst_a_n = '0' then
      q <= '0';
    elsif rising_edge(clkb) then
      q <= d;
    end if;
  end process;
end architecture;
