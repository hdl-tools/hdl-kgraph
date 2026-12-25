library ieee;
use ieee.std_logic_1164.all;

entity top is
  port (ca, d : in std_logic; e : in std_logic_vector(2 downto 0); z, y : out std_logic);
end entity;

architecture rtl of top is
  signal g : std_logic_vector(2 downto 0);
begin
  process (ca) begin
    if rising_edge(ca) then g <= e; end if;
  end process;
  process (g) begin
    if rising_edge(g(1)) then z <= g(2); end if;
  end process;
  process (g) begin
    if rising_edge(g(1)) then y <= d; end if;
  end process;
end architecture;
