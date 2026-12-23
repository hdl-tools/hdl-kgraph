-- #418: the VHDL twin of leaf.sv (#397).
library ieee; use ieee.std_logic_1164.all;
entity leaf_a is port (ca, cb, d, e : in std_logic; q : out std_logic); end entity;
architecture rtl of leaf_a is signal n : std_logic;
begin
  process (ca) begin if rising_edge(ca) then n <= d xor e; end if; end process;
  process (cb) begin if rising_edge(cb) then q <= n; end if; end process;
end architecture;
library ieee; use ieee.std_logic_1164.all;
entity leaf_b is port (ca, cb, d : in std_logic; q : out std_logic); end entity;
architecture rtl of leaf_b is signal m : std_logic;
begin
  process (ca) begin if rising_edge(ca) then m <= d; end if; end process;
  process (cb) begin if rising_edge(cb) then q <= m; end if; end process;
end architecture;
library ieee; use ieee.std_logic_1164.all;
entity mid_a is port (ca, cb, d : in std_logic; q : out std_logic); end entity;
architecture rtl of mid_a is
begin
  y_z : entity work.leaf_a port map (ca => ca, cb => cb, d => d, e => d, q => q);
end architecture;
library ieee; use ieee.std_logic_1164.all;
entity mid_b is port (ca, cb, d : in std_logic; q : out std_logic); end entity;
architecture rtl of mid_b is
begin
  z : entity work.leaf_b port map (ca => ca, cb => cb, d => d, q => q);
end architecture;
library ieee; use ieee.std_logic_1164.all;
entity top is port (ca, cb, d0, d1 : in std_logic; q0, q1 : out std_logic); end entity;
architecture rtl of top is
begin
  u_x   : entity work.mid_a port map (ca => ca, cb => cb, d => d0, q => q0);
  u_x_y : entity work.mid_b port map (ca => ca, cb => cb, d => d1, q => q1);
end architecture;
