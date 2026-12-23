-- leaf: n launched on ca, read on cb (unsynchronized); two copies u_x.y_z and u_w.y_z.
library ieee; use ieee.std_logic_1164.all;
entity leaf is port (ca, cb, d : in std_logic; q : out std_logic); end entity;
architecture rtl of leaf is
  signal N : std_logic;
begin
  process (ca) begin if rising_edge(ca) then N <= d; end if; end process;
  process (cb) begin if rising_edge(cb) then q <= N; end if; end process;
end architecture;
library ieee; use ieee.std_logic_1164.all;
entity mid is port (ca, cb, d : in std_logic; q : out std_logic); end entity;
architecture rtl of mid is
begin
  Y_Z : entity work.leaf port map (ca => ca, cb => cb, d => d, q => q);
end architecture;
library ieee; use ieee.std_logic_1164.all;
entity top is port (ca, cb, d0, d1 : in std_logic; q0, q1 : out std_logic); end entity;
architecture rtl of top is
begin
  U_X : entity work.mid port map (ca => ca, cb => cb, d => d0, q => q0);
  U_W : entity work.mid port map (ca => ca, cb => cb, d => d1, q => q1);
end architecture;
