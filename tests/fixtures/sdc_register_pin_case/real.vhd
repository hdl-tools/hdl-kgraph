-- #437: the VHDL twin of real.sv, without the black box.
library ieee; use ieee.std_logic_1164.all;
entity leaf is port (cb, d : in std_logic; q : out std_logic); end entity;
architecture rtl of leaf is
begin
  p : process (cb) begin if rising_edge(cb) then q <= d; end if; end process;
end architecture;
library ieee; use ieee.std_logic_1164.all;
entity one is port (ca, cb, d : in std_logic; q : out std_logic); end entity;
architecture rtl of one is
  signal x : std_logic;
begin
  p : process (ca) begin if rising_edge(ca) then x <= d; end if; end process;
  s_reg : entity work.leaf port map (cb => cb, d => x, q => q);
end architecture;
library ieee; use ieee.std_logic_1164.all;
entity two is port (ca, cb, d : in std_logic; q : out std_logic); end entity;
architecture rtl of two is
  signal x, s : std_logic;
begin
  p1 : process (ca) begin if rising_edge(ca) then x <= d; end if; end process;
  p2 : process (cb) begin if rising_edge(cb) then s <= x; end if; end process;
  q <= s;
end architecture;
library ieee; use ieee.std_logic_1164.all;
entity top is port (ca, cb : in std_logic; d : in std_logic_vector(1 downto 0);
  q : out std_logic_vector(1 downto 0)); end entity;
architecture rtl of top is
begin
  u1 : entity work.one port map (ca => ca, cb => cb, d => d(0), q => q(0));
  u2 : entity work.two port map (ca => ca, cb => cb, d => d(1), q => q(1));
end architecture;
