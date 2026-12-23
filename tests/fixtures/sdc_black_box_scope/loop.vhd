-- Black boxes in a VHDL loop: g's are on the architecture's a, h's on the n
-- each iteration of h declares.
library ieee;
use ieee.std_logic_1164.all;
entity top is
  port (ca, cb, d, e : in std_logic; q : out std_logic; w, x, z : out std_logic_vector(1 downto 0));
end entity;
architecture rtl of top is
  component bbcell
    port (A : in std_logic; Y : out std_logic);
  end component;
  signal a : std_logic;
begin
  process (ca) begin
    if rising_edge(ca) then a <= d; end if;
  end process;
  process (cb) begin
    if rising_edge(cb) then q <= a; end if;
  end process;
  g : for i in 0 to 1 generate
    u_bb : bbcell port map (A => a, Y => x(i));
  end generate;
  h : for i in 0 to 1 generate
    signal n : std_logic;
  begin
    process (ca) begin
      if rising_edge(ca) then n <= e; end if;
    end process;
    process (cb) begin
      if rising_edge(cb) then w(i) <= n; end if;
    end process;
    u_in : bbcell port map (A => n, Y => z(i));
  end generate;
end architecture;
